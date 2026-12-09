"""The orchestrator: a state machine whose stages run as persistent jobs (see jobs.py and worker.py).

``start`` and ``execute`` only validate and enqueue; a worker (embedded in the API process or a separate
``python -m app.worker``) claims the job and calls ``run_job``. With ``background=False`` (benchmarks,
tests) the stage runs inline instead.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import logging
import os
import threading
from typing import Callable
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from . import approute, codegen, connections, executor, explorer, generator, infra, lifecycle, manual, reporter
from .ai import GeminiDesigner, estimate_cost
from .config import Settings
from .db import Store
from .jobs import JobCancelled, JobQueue, QueueFull, RunBusy
from .logs import run_id_var
from .models import ReviewStatus, RunStage
from .safety import read_posts, validate_target, validate_write_scope
from .sessions import SessionError, SessionManager
from .steps import accept_drafts

log = logging.getLogger(__name__)


class Checkpoint:
    """Cancellation token passed through a job: ``check()`` raises JobCancelled once cancel is requested."""

    def __init__(self, event: threading.Event | None = None) -> None:
        self.event = event or threading.Event()

    def check(self) -> None:
        if self.event.is_set():
            raise JobCancelled()

    def wrap(self, fn: Callable[[str], None]) -> Callable[[str], None]:
        def progress(message: str) -> None:
            self.check()
            fn(message)
        return progress


class Pipeline:
    def __init__(self, settings: Settings, store: Store, sessions: SessionManager | None = None,
                 queue: JobQueue | None = None) -> None:
        self.settings = settings
        self.store = store
        self.sessions = sessions
        self.queue = queue or JobQueue(store.path)

    def run_dir(self, run_id: int) -> Path:
        return self.settings.data_dir / "runs" / str(run_id)

    def is_busy(self, run_id: int) -> bool:
        return self.queue.active(run_id) is not None

    def _enqueue(self, run_id: int, kind: str, prev_stage: str | None, waiting: str) -> None:
        try:
            self.queue.enqueue(run_id, kind, prev_stage)
        except (QueueFull, RunBusy):
            raise
        job = self.queue.active(run_id) or {}
        ahead = max(0, (job.get("position") or 1) - 1)
        self.store.set_stage(run_id, RunStage.QUEUED,
                             f"{waiting} ({ahead} job{'s' if ahead != 1 else ''} ahead)" if ahead else waiting)

    def cancel(self, run_id: int) -> str:
        """Cancel the run's queued or running job. Returns 'cancelled' (it had not started) or 'cancelling'."""
        job = self.queue.request_cancel(run_id)
        if not job:
            raise RuntimeError("Nothing to cancel: the run has no queued or running job.")
        if job["state"] == "queued":
            self._after_cancel(job, "before it started, at the user's request")
            return "cancelled"
        return "cancelling"  # the stage's own progress messages continue until it stops (about a second)

    def _after_cancel(self, job: dict, when: str) -> None:
        if job["kind"] == "execute" and job.get("prev_stage"):
            self.store.set_stage(job["run_id"], RunStage(job["prev_stage"]),
                                 f"Execution cancelled {when}; earlier results (if any) are unchanged")
        else:
            self.store.set_stage(job["run_id"], RunStage.FAILED, "Cancelled", f"Cancelled {when}.")

    def on_lost(self, job: dict) -> None:
        """The job's worker stopped responding (lease expired). The run cannot be trusted as finished."""
        self.store.set_stage(job["run_id"], RunStage.FAILED, "Interrupted",
                             f"The worker running this {job['kind']} stage stopped responding (crash, kill or "
                             "restart). It was not retried automatically; start it again.")

    def run_job(self, job: dict, cancel: threading.Event | None = None) -> tuple[str, str | None]:
        """Run one claimed job to the end. Returns (final job state, error)."""
        run_id, checkpoint = job["run_id"], Checkpoint(cancel)
        run_id_var.set(run_id)  # every log line of this job carries the run id
        try:
            checkpoint.check()
            (self._discover if job["kind"] == "discover" else self._execute)(run_id, checkpoint)
            return "succeeded", None
        except JobCancelled:
            log.info("run %s: %s job cancelled", run_id, job["kind"])
            self._after_cancel(job, "while running " + getattr(cancel, "reason", "at the user's request"))
            return "cancelled", "Cancelled by the user"
        except Exception as exc:  # keep the worker alive; surface the reason in the UI
            log.error("Run %s failed: %s", run_id, traceback.format_exc())
            error = f"{type(exc).__name__}: {exc}"
            self.store.set_stage(run_id, RunStage.FAILED, "Run failed", error)
            return "failed", error

    # ---- stage 1-3: explore + generate ---------------------------------------
    def start(self, url: str, authorized: bool, ai_mode: str, max_screens: int | None, background: bool = True,
              session_id: str | None = None, write_scope: list[str] | None = None,
              seed_paths: list[str] | None = None, coverage: str = "standard", write_mode: str | None = None,
              test_env_confirmed: bool = False) -> int:
        target = validate_target(url, authorized)  # raises UnsafeTargetError
        scope = validate_write_scope(write_scope)  # raises UnsafeTargetError for checkout/payment/etc.
        mode = write_mode or ("scope" if scope else "read_only")
        if mode not in ("read_only", "scope", "test_env"):
            raise ValueError("write_mode must be read_only, scope or test_env.")
        if mode == "scope" and not scope:
            raise ValueError("Approved write paths mode needs at least one path pattern.")
        if mode != "scope":
            scope = []
        if mode == "test_env" and not test_env_confirmed:
            raise ValueError("Test-environment mode needs the confirmation that this site is a test environment "
                             "where AutoTest may create, edit and delete its own autotest-… records.")
        if mode != "read_only" and not authorized and not target.is_local:
            raise ValueError("Approved write mode needs the authorization confirmation.")
        seeds = [p.strip() for p in (seed_paths or []) if p and p.strip().startswith("/")][:10]
        if ai_mode == "gemini" and not self.settings.gemini_configured:
            raise ValueError("Gemini is not configured (GEMINI_API_KEY). Choose rule-based mode.")
        if session_id:
            if not self.sessions:
                raise ValueError("Sessions are not available.")
            self.sessions.usable(session_id, target.origin)  # raises SessionError (a ValueError-like)
        if coverage not in ("standard", "full"):
            raise ValueError("coverage must be 'standard' or 'full'.")
        cap = self.settings.max_screens_full if coverage == "full" else self.settings.max_screens
        limit = max(1, min(max_screens or cap, cap))
        if background and self.queue.stats()["queued"] >= self.queue.max_queued:
            raise QueueFull("The job queue is full; try again when some runs have finished.")
        run_id = self.store.create_run(target.url, ai_mode, limit, session_id,
                                       {"write_scope": scope, "write_mode": mode, "seed_paths": seeds,
                                        "coverage": coverage})
        if background:
            try:
                self._enqueue(run_id, "discover", None, "Waiting for a worker to explore the site")
            except (QueueFull, RunBusy) as exc:
                self.store.set_stage(run_id, RunStage.FAILED, "Not started", str(exc))
                raise
        else:
            self._discover(run_id, Checkpoint())
        return run_id

    def rerun(self, base_run_id: int, session_id: str | None = None, note: str = "") -> int:
        """A new run with the approved test cases of `base_run_id` (as a person reviewed them), ready to execute
        against the application as it is now. Nothing is explored, generated or approved here."""
        base = self.store.get_run(base_run_id)
        if not base:
            raise ValueError(f"Run {base_run_id} does not exist.")
        approved = [c for c in self.store.get_test_cases(base_run_id)
                    if c.status == ReviewStatus.APPROVED and c.automation != "manual"]
        if not approved:
            raise ValueError(f"Run {base_run_id} has no approved automated test cases to run again.")
        target = validate_target(base["url"], authorized=True)
        if session_id:
            self.sessions.usable(session_id, target.origin)
        session_id = session_id or base.get("session_id")
        options = {**(base.get("options") or {}), "rerun_of": base_run_id, "rerun_note": note[:120]}
        run_id = self.store.create_run(base["url"], base["ai_mode"], base["max_screens"], session_id, options)
        self.store.save_screens(run_id, self.store.get_screens(base_run_id))
        self.store.save_test_cases(run_id, approved)
        previous = base.get("summary") or {}
        self.store.set_summary(run_id, {k: previous.get(k) for k in (
            "generation_stats", "generation_warnings", "exploration_warnings", "coverage_gaps", "infrastructure")
            if previous.get(k) is not None})
        if base.get("connections"):
            self.store.set_connections(run_id, base["connections"])
        src, dst = self.run_dir(base_run_id), self.run_dir(run_id)
        dst.mkdir(parents=True, exist_ok=True)
        for shot in src.glob("*.png"):  # the screens' screenshots, shown in the report
            shutil.copyfile(shot, dst / shot.name)
        self.store.set_stage(run_id, RunStage.AWAITING_REVIEW,
                             f"{len(approved)} approved test cases copied from run {base_run_id}"
                             + (f" ({note})" if note else ""))
        return run_id

    # ---- signing in again when a session expires during a run -----------------------------------
    def _relogin(self, session_id: str, progress: Callable[[str], None]) -> Callable[[], dict | None] | None:
        """For a session with a saved credential: sign in again (AutoTest types the username and password on the
        login page and checks it worked) and return the new storage state; None when that fails."""
        meta = self.sessions.get(session_id) or {}
        if not meta.get("credential_id"):
            return None  # a manual login: only the person can sign in again

        def again() -> dict | None:
            try:
                if not self.sessions.refresh(session_id):
                    return None
            except SessionError as exc:
                progress(f"Signing in again failed: {exc}")
                return None
            progress("Signed in again with the saved credential")
            return self.sessions.vault.load(session_id)
        return again

    def _refresh_file(self, session_id: str, state_file: Path) -> Callable[[], bool] | None:
        """Like _relogin, for test execution: the new session replaces the tests' 0600 session file."""
        again = self._relogin(session_id, lambda _m: None)
        if again is None:
            return None

        def refresh() -> bool:
            state = again()
            if not state:
                return False
            state_file.write_text(json.dumps(state))  # same file, still 0600; removed after the run
            return True
        return refresh

    def _discover(self, run_id: int, checkpoint: Checkpoint) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)  # already attested at start
        progress = checkpoint.wrap(lambda m: self.store.set_stage(run_id, RunStage.EXPLORING, m))
        progress("Starting browser")
        state, login_url, explore_warnings, gaps = None, None, [], {}
        progress("Checking DNS, network, TLS and server health")
        infrastructure = infra.check(target.url)
        blocking = next((c for c in infrastructure["checks"] if c["status"] == "failed"
                         and c["name"] in ("DNS", "Network policy", "TCP", "TLS")), None)
        if blocking:  # exploring could not reach the site: say why instead of a browser error
            self.store.set_summary(run_id, {"infrastructure": infrastructure})
            raise RuntimeError(f"{blocking['name']} check failed: {blocking['detail']}")
        api_log = infra.ApiLog(target.origin)
        relogin = self._relogin(run["session_id"], progress) if run.get("session_id") else None
        if run.get("session_id"):
            meta = self.sessions.usable(run["session_id"], target.origin)
            if self.sessions.refresh(run["session_id"]):
                progress("Signed in with the saved credential")
            state, login_url = self.sessions.vault.load(run["session_id"]), meta["login_url"]
        approute.forget(target.origin)  # decided afresh each run: the server may have been fixed
        listed_reads = sorted(read_posts())  # an invalid entry stops the run here, before any request
        if listed_reads:
            explore_warnings.append(
                "POST requests to these paths were let through as reads (AUTOTEST_READ_POSTS, set by you): "
                + ", ".join(listed_reads) + ". Every other POST stays blocked in read-only exploring and tests.")
        screens = explorer.explore(target.url, target.origin, self.run_dir(run_id) / "screens",
                                   max_screens=run["max_screens"], nav_timeout_ms=self.settings.nav_timeout_ms,
                                   progress=progress, storage_state=state, login_url=login_url,
                                   warnings=explore_warnings, gaps=gaps, api_log=api_log, relogin=relogin, write_scope=run["options"].get("write_scope") or [],
                                   seed_paths=run["options"].get("seed_paths") or [],
                                   context_options=self.settings.context_options(),
                                   coverage=run["options"].get("coverage") or "standard",
                                   write_mode=run["options"].get("write_mode") or "read_only",
                                   probe_workers=self.settings.explore_workers,
                                   time_budget_s=self.settings.explore_time_full_s
                                   if run["options"].get("coverage") == "full" else explorer.DEFAULT_TIME_BUDGET_S)
        del state
        infrastructure["apis"] = api_log.summary()
        routed = approute.finding(target.origin)
        if routed:  # a real finding about the server, and how the generated tests must open pages
            infrastructure["app_entry"] = routed
            explore_warnings.append(
                f"The server does not open inner pages by their address: {routed['example']} was redirected to "
                f"{routed['redirected_to']}" + (f" (HTTP {routed['status']})" if routed.get("status") else "") +
                ". People who refresh or bookmark an inner page hit this. AutoTest opened inner pages from "
                f"{routed['entry']} through the app's own navigation instead.")
        self.store.save_screens(run_id, screens)
        if not screens:
            raise RuntimeError("No screens could be explored at this URL.")

        designer = None
        if run["ai_mode"] == "gemini":
            designer = GeminiDesigner(self.settings.gemini_api_key or "", self.settings.gemini_model)
        checkpoint.check()
        gen_progress = checkpoint.wrap(lambda m: self.store.set_stage(run_id, RunStage.GENERATING, m))
        gen_stats: dict = {}
        screens, cases, warnings = generator.generate(screens, designer, gen_progress, stats=gen_stats,
                                                      coverage=run["options"].get("coverage") or "standard")
        if gen_stats.get("gemini"):
            gen_stats["gemini"]["cost"] = estimate_cost(gen_stats["gemini"])
        checkpoint.check()
        drafts = lifecycle.cases(screens)  # test-environment mode: observed add/edit/delete of own records
        if drafts:
            start = max((int(c.id[3:]) for c in cases if c.id[3:].isdigit()), default=0) + 1
            added, rejected = accept_drafts(drafts, screens, start_index=start)
            cases += added
            warnings += [f"Rejected: {r}" for r in rejected]
        forms = connections.detect(screens)
        if forms and self.sessions and self.sessions.credentials:
            connections.auto_link(forms, self.sessions.credentials.list())
            for form in forms:
                if form.credential_id:
                    added, rejected = self.connection_cases(form, screens, cases)
                    cases += added
                    warnings += [f"Rejected: {r}" for r in rejected]
        # controls AutoTest saw but will not use (jobs, payment, existing data...): listed for a tester, never run
        start = max((int(c.id[3:]) for c in cases if c.id[3:].isdigit()), default=0) + 1
        cases += manual.cases(screens, cases, run["options"].get("write_mode") or "read_only", start)
        self.store.save_screens(run_id, screens)
        self.store.save_test_cases(run_id, cases)
        self.store.set_connections(run_id, [f.model_dump() for f in forms])
        self.store.set_summary(run_id, {"generation_warnings": warnings, "exploration_warnings": explore_warnings,
                                        "generation_stats": gen_stats, "coverage_gaps": gaps,
                                        "infrastructure": infrastructure})
        log.info("run=%s stage=generated screens=%d cases=%d", run_id, len(screens), len(cases))
        self.store.set_stage(run_id, RunStage.AWAITING_REVIEW,
                             f"{len(screens)} screens, {len(cases)} test cases ready for review")

    # ---- connection forms: saved details linked by name or by a person ---------------
    def connection_cases(self, form: "connections.ConnectionForm", screens, existing) -> tuple[list, list[str]]:
        """Cases for a linked connection form, numbered after the run's existing cases."""
        cred = self.sessions.credentials.get(form.credential_id) if form.credential_id else None
        if not cred:
            form.case_ids = []
            return [], []
        drafts = [(form.screen_id, d, "connection") for d in connections.cases(form, screens, cred["name"])]
        start = max((int(c.id[3:]) for c in existing if c.id[3:].isdigit()), default=0) + 1
        added, rejected = accept_drafts(drafts, screens, start_index=start)
        form.case_ids = [c.id for c in added]
        return added, rejected

    def link_connection(self, run_id: int, key: str, credential_id: str | None) -> dict:
        """Link (or unlink, with None) a saved credential to one of the run's connection forms. The form's
        previous connection cases are removed and new ones added for review."""
        run = self.store.get_run(run_id)
        forms = [connections.ConnectionForm(**f) for f in run.get("connections") or []]
        form = next((f for f in forms if f.key == key), None)
        if not form:
            raise KeyError(key)
        if form.case_ids:
            self.store.delete_test_cases(run_id, form.case_ids)
        form.credential_id, form.mapping, form.linked_by, form.case_ids = None, {}, None, []
        added: list = []
        if credential_id:
            cred = self.sessions.credentials.get(credential_id) if self.sessions and self.sessions.credentials else None
            if not cred:
                raise ValueError("Credential not found.")
            if cred.get("login_url"):
                raise ValueError("That is a login, not connection details.")
            mapping, missing = connections.match(form, cred)
            if missing:
                raise ValueError(f"'{cred['name']}' has no field for: {', '.join(missing)}. Edit it to add "
                                 "them, or save new details for this form.")
            form.credential_id, form.mapping, form.linked_by = credential_id, mapping, "user"
            screens = self.store.get_screens(run_id)
            added, _ = self.connection_cases(form, screens, self.store.get_test_cases(run_id))
            for case in added:
                self.store.upsert_test_case(run_id, case)
        self.store.set_connections(run_id, [f.model_dump() for f in forms])
        return {"form": form.model_dump(), "added_cases": [c.id for c in added]}

    # ---- stage 4-6: build + execute + report ---------------------------------
    def execute(self, run_id: int, background: bool = True) -> None:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        if run["stage"] not in (RunStage.AWAITING_REVIEW.value, RunStage.COMPLETED.value, RunStage.FAILED.value):
            raise RuntimeError(f"Run is in stage '{run['stage']}' and cannot be executed now.")
        approved = [c for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]
        if not approved:
            raise RuntimeError("Approve at least one test case first.")
        if all(c.automation == "manual" for c in approved):
            raise RuntimeError("Only manual cases are approved. They are listed for a tester and never run by "
                               "AutoTest: approve at least one automated case.")
        if background:
            self._enqueue(run_id, "execute", run["stage"], "Waiting for a worker to run the approved tests")
        else:
            self._execute(run_id, Checkpoint())

    def _execute(self, run_id: int, checkpoint: Checkpoint) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)
        screens = self.store.get_screens(run_id)
        approved_all = [c for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]
        approved = [c for c in approved_all if c.automation != "manual"]  # manual cases are never executed
        manual_cases = [c for c in approved_all if c.automation == "manual"]
        base = self.run_dir(run_id)

        checkpoint.check()
        self.store.set_stage(run_id, RunStage.BUILDING, f"Generating scripts for {len(approved)} approved cases")
        suite = codegen.build_suite(approved, screens, target.origin, base / "tests")

        scope = run["options"].get("write_scope") or []
        write_mode = run["options"].get("write_mode") or ("scope" if scope else "read_only")
        mode = ("test-environment mode (own autotest-… records only)" if write_mode == "test_env" else
                f"approved write mode ({', '.join(scope)})" if scope else "read-only mode")
        self.store.set_stage(run_id, RunStage.EXECUTING, f"Running {len(approved)} tests in headless Chromium, {mode}")
        index = json.loads((suite / "index.json").read_text()) if (suite / "index.json").exists() else {}
        started = time.monotonic()
        refresh_session = None
        with contextlib.ExitStack() as stack:
            extra_env = dict(self.settings.browser_env())
            if run.get("session_id"):
                self.sessions.usable(run["session_id"], target.origin)
                self.sessions.refresh(run["session_id"])  # a fresh sign-in, not cookies from the exploration
                state_file = stack.enter_context(
                    self.sessions.vault.temp_file(run["session_id"], self.settings.data_dir / "tmp"))
                extra_env["AUTOTEST_STORAGE_STATE"] = str(state_file)
                meta = self.sessions.get(run["session_id"]) or {}
                if meta.get("login_url"):  # a test sent to the login page then counts as "session expired"
                    extra_env["AUTOTEST_LOGIN_PATH"] = urlsplit(meta["login_url"]).path or "/"
                refresh_session = self._refresh_file(run["session_id"], state_file)
            app_entry = ((run.get("summary") or {}).get("infrastructure") or {}).get("app_entry") or {}
            if app_entry.get("entry"):  # pages are opened from the app's entry page, as during exploring
                extra_env["AUTOTEST_APP_ENTRY"] = app_entry["entry"]
            forms = [connections.ConnectionForm(**f) for f in run.get("connections") or []]
            if forms and self.sessions and self.sessions.credentials:
                # only the credentials linked to this run, and only into the test process
                extra_env.update(connections.environment(forms, self.sessions.credentials.values))
            timeout_s = self.settings.exec_timeout_s
            if run["options"].get("coverage") == "full":  # hundreds of cases: allow ~8 s each
                timeout_s = max(timeout_s, 60 + 8 * len(approved))
            results, _ = executor.execute(suite, approved, timeout_s=timeout_s,
                                          action_timeout_ms=self.settings.action_timeout_ms,
                                          nav_timeout_ms=self.settings.nav_timeout_ms, extra_env=extra_env,
                                          write_scope=scope, write_mode=write_mode, origin=target.origin,
                                          script_index=index,
                                          cancel=checkpoint.event, workers=self.settings.exec_workers,
                                          refresh_session=refresh_session)
        checkpoint.check()  # cancelled while the tests ran: partial results are discarded, not saved
        elapsed = round(time.monotonic() - started, 1)
        self.store.save_results(run_id, results)

        self.store.set_stage(run_id, RunStage.REPORTING, "Writing report")
        previous = run.get("summary") or {}
        all_cases = self.store.get_test_cases(run_id)
        summary = reporter.summarize(screens, approved, results, all_cases=all_cases,
                                     generation_stats=previous.get("generation_stats") or {},
                                     duration_s=elapsed, write_scope=scope, write_mode=write_mode,
                                     history=previous.get("execution_history") or [], manual=manual_cases)
        for key in ("generation_warnings", "exploration_warnings", "generation_stats"):
            summary[key] = previous.get(key, [])
        summary["coverage_gaps"] = previous.get("coverage_gaps") or {}
        summary["infrastructure"] = previous.get("infrastructure") or {}
        env_file = suite / "environment.json"
        if env_file.exists():  # browser version and context settings the tests really ran with
            try:
                summary["environment"] = json.loads(env_file.read_text())
            except ValueError:
                summary["environment"] = None
        reporter.write_html(base / "report.html", run, summary, screens, approved, results)
        self.store.set_summary(run_id, summary)
        log.info("run=%s stage=completed passed=%s failed=%s blocked=%s", run_id, summary["passed"],
                 summary["failed"], summary["blocked"])
        self.store.set_stage(run_id, RunStage.COMPLETED,
                             f"Executed {summary['total']}: {summary['passed']} passed, "
                             f"{summary['failed'] + summary['error']} failed, {summary['blocked']} blocked (not verified), "
                             f"{summary['skipped']} skipped")
