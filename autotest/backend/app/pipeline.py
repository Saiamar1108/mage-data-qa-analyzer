"""The orchestrator: a plain state machine running each stage in a background thread."""

from __future__ import annotations

import contextlib
import logging
import threading
import traceback
from pathlib import Path

from . import codegen, executor, explorer, generator, reporter
from .ai import GeminiDesigner, estimate_cost
from .config import Settings
from .db import Store
from .models import ReviewStatus, RunStage
from .safety import validate_target
from .sessions import SessionManager

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, settings: Settings, store: Store, sessions: SessionManager | None = None) -> None:
        self.settings = settings
        self.store = store
        self.sessions = sessions
        self._active: set[int] = set()
        self._lock = threading.Lock()
        self._origins: dict[int, str] = {}

    def run_dir(self, run_id: int) -> Path:
        return self.settings.data_dir / "runs" / str(run_id)

    def is_busy(self, run_id: int) -> bool:
        return run_id in self._active

    def _spawn(self, run_id: int, fn) -> None:
        with self._lock:
            if run_id in self._active:
                raise RuntimeError("This run is already busy.")
            self._active.add(run_id)

        def wrapper() -> None:
            try:
                fn(run_id)
            except Exception as exc:  # keep the server alive; surface the reason in the UI
                log.error("Run %s failed: %s", run_id, traceback.format_exc())
                self.store.set_stage(run_id, RunStage.FAILED, "Run failed", f"{type(exc).__name__}: {exc}")
            finally:
                with self._lock:
                    self._active.discard(run_id)

        threading.Thread(target=wrapper, daemon=True, name=f"run-{run_id}").start()

    # ---- stage 1-3: explore + generate ---------------------------------------
    def start(self, url: str, authorized: bool, ai_mode: str, max_screens: int | None, background: bool = True,
              session_id: str | None = None) -> int:
        target = validate_target(url, authorized)  # raises UnsafeTargetError
        if ai_mode == "gemini" and not self.settings.gemini_configured:
            raise ValueError("Gemini is not configured (GEMINI_API_KEY). Choose rule-based mode.")
        if session_id:
            if not self.sessions:
                raise ValueError("Sessions are not available.")
            self.sessions.usable(session_id, target.origin)  # raises SessionError (a ValueError-like)
        limit = max(1, min(max_screens or self.settings.max_screens, self.settings.max_screens))
        run_id = self.store.create_run(target.url, ai_mode, limit, session_id)
        self._origins[run_id] = target.origin
        if background:
            self._spawn(run_id, self._discover)
        else:
            self._discover(run_id)
        return run_id

    def _discover(self, run_id: int) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)  # already attested at start
        progress = lambda m: self.store.set_stage(run_id, RunStage.EXPLORING, m)  # noqa: E731
        progress("Starting browser")
        state, login_url, explore_warnings = None, None, []
        if run.get("session_id"):
            meta = self.sessions.usable(run["session_id"], target.origin)
            state, login_url = self.sessions.vault.load(run["session_id"]), meta["login_url"]
        screens = explorer.explore(target.url, target.origin, self.run_dir(run_id) / "screens",
                                   max_screens=run["max_screens"], nav_timeout_ms=self.settings.nav_timeout_ms,
                                   progress=progress, storage_state=state, login_url=login_url,
                                   warnings=explore_warnings)
        del state
        self.store.save_screens(run_id, screens)
        if not screens:
            raise RuntimeError("No screens could be explored at this URL.")

        designer = None
        if run["ai_mode"] == "gemini":
            designer = GeminiDesigner(self.settings.gemini_api_key or "", self.settings.gemini_model)
        gen_progress = lambda m: self.store.set_stage(run_id, RunStage.GENERATING, m)  # noqa: E731
        gen_stats: dict = {}
        screens, cases, warnings = generator.generate(screens, designer, gen_progress, stats=gen_stats)
        if gen_stats.get("gemini"):
            gen_stats["gemini"]["cost"] = estimate_cost(gen_stats["gemini"])
        self.store.save_screens(run_id, screens)
        self.store.save_test_cases(run_id, cases)
        self.store.set_summary(run_id, {"generation_warnings": warnings, "exploration_warnings": explore_warnings,
                                        "generation_stats": gen_stats})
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
            self._spawn(run_id, self._execute)
        else:
            self._execute(run_id)

    def _execute(self, run_id: int) -> None:
        run = self.store.get_run(run_id)
        target = validate_target(run["url"], authorized=True)
        screens = self.store.get_screens(run_id)
        approved = [c for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]
        base = self.run_dir(run_id)

        self.store.set_stage(run_id, RunStage.BUILDING, f"Generating scripts for {len(approved)} approved cases")
        suite = codegen.build_suite(approved, screens, target.origin, base / "tests")

        self.store.set_stage(run_id, RunStage.EXECUTING, f"Running {len(approved)} tests in headless Chromium")
        with contextlib.ExitStack() as stack:
            extra_env = {}
            if run.get("session_id"):
                self.sessions.usable(run["session_id"], target.origin)
                state_file = stack.enter_context(
                    self.sessions.vault.temp_file(run["session_id"], self.settings.data_dir / "tmp"))
                extra_env["AUTOTEST_STORAGE_STATE"] = str(state_file)
            results, _ = executor.execute(suite, approved, timeout_s=self.settings.exec_timeout_s,
                                          action_timeout_ms=self.settings.action_timeout_ms,
                                          nav_timeout_ms=self.settings.nav_timeout_ms, extra_env=extra_env)
        self.store.save_results(run_id, results)

        self.store.set_stage(run_id, RunStage.REPORTING, "Writing report")
        summary = reporter.summarize(screens, approved, results)
        for key in ("generation_warnings", "exploration_warnings", "generation_stats"):
            summary[key] = (run.get("summary") or {}).get(key, [])
        reporter.write_html(base / "report.html", run, summary, screens, approved, results)
        self.store.set_summary(run_id, summary)
        self.store.set_stage(run_id, RunStage.COMPLETED,
                             f"{summary['passed']}/{summary['total']} passed ({summary['pass_rate']}%)")
