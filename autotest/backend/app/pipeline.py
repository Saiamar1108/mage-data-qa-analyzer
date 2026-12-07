"""The orchestrator: a state machine whose stages run as persistent jobs (see jobs.py and worker.py).

``start`` and ``execute`` only validate and enqueue; a worker (embedded in the API process or a separate
``python -m app.worker``) claims the job and calls ``run_job``. With ``background=False`` (benchmarks,
tests) the stage runs inline instead.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from typing import Callable
import time
import traceback
from pathlib import Path

from . import codegen, executor, explorer, generator, reporter
from .ai import GeminiDesigner, estimate_cost
from .config import Settings
from .db import Store
from .jobs import JobCancelled, JobQueue, QueueFull, RunBusy
from .logs import run_id_var
from .models import ReviewStatus, RunStage
from .safety import validate_target, validate_write_scope
from .sessions import SessionManager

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
              seed_paths: list[str] | None = None) -> int:
        target = validate_target(url, authorized)  # raises UnsafeTargetError
        scope = validate_write_scope(write_scope)  # raises UnsafeTargetError for checkout/payment/etc.
        if scope and not authorized and not target.is_local:
            raise ValueError("Approved write mode needs the authorization confirmation.")
        seeds = [p.strip() for p in (seed_paths or []) if p and p.strip().startswith("/")][:10]
        if ai_mode == "gemini" and not self.settings.gemini_configured:
            raise ValueError("Gemini is not configured (GEMINI_API_KEY). Choose rule-based mode.")
        if session_id:
            if not self.sessions:
                raise ValueError("Sessions are not available.")
            self.sessions.usable(session_id, target.origin)  # raises SessionError (a ValueError-like)
        limit = max(1, min(max_screens or self.settings.max_screens, self.settings.max_screens))
        if background and self.queue.stats()["queued"] >= self.queue.max_queued:
            raise QueueFull("The job queue is full; try again when some runs have finished.")
        run_id = self.store.create_run(target.url, ai_mode, limit, session_id,
                                       {"write_scope": scope, "seed_paths": seeds})
        if background:
            try:
                self._enqueue(run_id, "discover", None, "Waiting for a worker to explore the site")
            except (QueueFull, RunBusy) as exc:
                self.store.set_stage(run_id, RunStage.FAILED, "Not started", str(exc))
                raise
        else:
            self._discover(run_id, Checkpoint())
        return run_id

    def _discover(self, run_id: int, checkpoint: Checkpoint) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)  # already attested at start
        progress = checkpoint.wrap(lambda m: self.store.set_stage(run_id, RunStage.EXPLORING, m))
        progress("Starting browser")
        state, login_url, explore_warnings = None, None, []
        if run.get("session_id"):
            meta = self.sessions.usable(run["session_id"], target.origin)
            state, login_url = self.sessions.vault.load(run["session_id"]), meta["login_url"]
        screens = explorer.explore(target.url, target.origin, self.run_dir(run_id) / "screens",
                                   max_screens=run["max_screens"], nav_timeout_ms=self.settings.nav_timeout_ms,
                                   progress=progress, storage_state=state, login_url=login_url,
                                   warnings=explore_warnings, write_scope=run["options"].get("write_scope") or [],
                                   seed_paths=run["options"].get("seed_paths") or [],
                                   context_options=self.settings.context_options())
        del state
        self.store.save_screens(run_id, screens)
        if not screens:
            raise RuntimeError("No screens could be explored at this URL.")

        designer = None
        if run["ai_mode"] == "gemini":
            designer = GeminiDesigner(self.settings.gemini_api_key or "", self.settings.gemini_model)
        checkpoint.check()
        gen_progress = checkpoint.wrap(lambda m: self.store.set_stage(run_id, RunStage.GENERATING, m))
        gen_stats: dict = {}
        screens, cases, warnings = generator.generate(screens, designer, gen_progress, stats=gen_stats)
        if gen_stats.get("gemini"):
            gen_stats["gemini"]["cost"] = estimate_cost(gen_stats["gemini"])
        checkpoint.check()
        self.store.save_screens(run_id, screens)
        self.store.save_test_cases(run_id, cases)
        self.store.set_summary(run_id, {"generation_warnings": warnings, "exploration_warnings": explore_warnings,
                                        "generation_stats": gen_stats})
        log.info("run=%s stage=generated screens=%d cases=%d", run_id, len(screens), len(cases))
        self.store.set_stage(run_id, RunStage.AWAITING_REVIEW,
                             f"{len(screens)} screens, {len(cases)} test cases ready for review")

    # ---- stage 4-6: build + execute + report ---------------------------------
    def execute(self, run_id: int, background: bool = True) -> None:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(run_id)
        if run["stage"] not in (RunStage.AWAITING_REVIEW.value, RunStage.COMPLETED.value, RunStage.FAILED.value):
            raise RuntimeError(f"Run is in stage '{run['stage']}' and cannot be executed now.")
        if not [c for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]:
            raise RuntimeError("Approve at least one test case first.")
        if background:
            self._enqueue(run_id, "execute", run["stage"], "Waiting for a worker to run the approved tests")
        else:
            self._execute(run_id, Checkpoint())

    def _execute(self, run_id: int, checkpoint: Checkpoint) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)
        screens = self.store.get_screens(run_id)
        approved = [c for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]
        base = self.run_dir(run_id)

        checkpoint.check()
        self.store.set_stage(run_id, RunStage.BUILDING, f"Generating scripts for {len(approved)} approved cases")
        suite = codegen.build_suite(approved, screens, target.origin, base / "tests")

        scope = run["options"].get("write_scope") or []
        mode = f"approved write mode ({', '.join(scope)})" if scope else "read-only mode"
        self.store.set_stage(run_id, RunStage.EXECUTING, f"Running {len(approved)} tests in headless Chromium, {mode}")
        index = json.loads((suite / "index.json").read_text()) if (suite / "index.json").exists() else {}
        started = time.monotonic()
        with contextlib.ExitStack() as stack:
            extra_env = dict(self.settings.browser_env())
            if run.get("session_id"):
                self.sessions.usable(run["session_id"], target.origin)
                state_file = stack.enter_context(
                    self.sessions.vault.temp_file(run["session_id"], self.settings.data_dir / "tmp"))
                extra_env["AUTOTEST_STORAGE_STATE"] = str(state_file)
            results, _ = executor.execute(suite, approved, timeout_s=self.settings.exec_timeout_s,
                                          action_timeout_ms=self.settings.action_timeout_ms,
                                          nav_timeout_ms=self.settings.nav_timeout_ms, extra_env=extra_env,
                                          write_scope=scope, origin=target.origin, script_index=index,
                                          cancel=checkpoint.event)
        checkpoint.check()  # cancelled while the tests ran: partial results are discarded, not saved
        elapsed = round(time.monotonic() - started, 1)
        self.store.save_results(run_id, results)

        self.store.set_stage(run_id, RunStage.REPORTING, "Writing report")
        previous = run.get("summary") or {}
        all_cases = self.store.get_test_cases(run_id)
        summary = reporter.summarize(screens, approved, results, all_cases=all_cases,
                                     generation_stats=previous.get("generation_stats") or {},
                                     duration_s=elapsed, write_scope=scope,
                                     history=previous.get("execution_history") or [])
        for key in ("generation_warnings", "exploration_warnings", "generation_stats"):
            summary[key] = previous.get(key, [])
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
