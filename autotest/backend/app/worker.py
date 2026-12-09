"""Job worker: claims queued jobs and runs them, renewing each job's lease while it runs.

Two ways to run it:

* embedded (default): the API process starts one worker thread on startup, so local development stays
  ``uvicorn app.main:app``. Set ``AUTOTEST_EMBEDDED_WORKER=0`` to switch it off.
* separate process(es): ``python -m app.worker``. Several workers may run on the same machine and share
  the SQLite database. The global concurrency limit (AUTOTEST_MAX_CONCURRENT_RUNS) holds across all of them.
  SQLite limits this to one host.

On SIGTERM/SIGINT a worker stops claiming, waits up to AUTOTEST_WORKER_GRACE_S (default 30 s) for running jobs,
then cancels them. Cancelled jobs stop the browser and test processes and leave the run cancelled, never
half-finished and marked complete.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time

from . import jobs
from .jobs import JobQueue, worker_id
from .pipeline import Pipeline

log = logging.getLogger("autotest.worker")
CANCEL_POLL_S = 1.0


class Worker:
    def __init__(self, pipeline: Pipeline, slots: int | None = None, poll_s: float = 1.0) -> None:
        self.pipeline = pipeline
        self.queue: JobQueue = pipeline.queue
        self.id = worker_id()
        self.slots = slots or self.queue.max_running
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._running: dict[int, tuple[threading.Thread, threading.Event]] = {}
        self._lock = threading.Lock()
        self._last_recover = 0.0
        self.thread: threading.Thread | None = None

    # ---- recovery -----------------------------------------------------------------
    def recover(self) -> None:
        for job in self.queue.expire_leases():
            log.warning("job %s (run %s, %s) lost its worker %s; marked failed", job["id"], job["run_id"],
                        job["kind"], job["worker_id"])
            self.pipeline.on_lost(job)
        orphans = self.pipeline.store.fail_orphaned_runs(self.queue.active_run_ids(), older_than_s=jobs.LEASE_S)
        if orphans:
            log.warning("runs %s were in progress without a job; marked failed", orphans)

    # ---- loop ---------------------------------------------------------------------
    def tick(self) -> int:
        """Reap finished jobs, recover lost ones, claim new ones. Returns how many jobs were started."""
        with self._lock:
            for job_id in [j for j, (t, _) in self._running.items() if not t.is_alive()]:
                del self._running[job_id]
        if time.monotonic() - self._last_recover > max(2.0, jobs.LEASE_S / 4):
            self.recover()
            self._last_recover = time.monotonic()
        started = 0
        while not self._stop.is_set() and len(self._running) < self.slots:
            job = self.queue.claim(self.id)
            if not job:
                break
            cancel = threading.Event()
            t = threading.Thread(target=self._run, args=(job, cancel), daemon=True, name=f"job-{job['id']}")
            with self._lock:
                self._running[job["id"]] = (t, cancel)
            t.start()
            started += 1
        return started

    def _run(self, job: dict, cancel: threading.Event) -> None:
        done = threading.Event()

        def beat() -> None:
            # Renew the lease every quarter lease; look for a cancel request every second so that
            # cancelling feels immediate without writing to the database every second.
            renew_every = max(0.5, jobs.LEASE_S / 4)
            last_renew = time.monotonic()
            while not done.wait(min(CANCEL_POLL_S, renew_every)):
                try:
                    if time.monotonic() - last_renew >= renew_every:
                        last_renew = time.monotonic()
                        if self.queue.heartbeat(job["id"], self.id):
                            cancel.set()
                    elif self.queue.cancel_requested(job["id"]):
                        cancel.set()
                except Exception:  # noqa: BLE001 - a missed beat is retried; the lease covers a few
                    log.exception("heartbeat failed for job %s", job["id"])

        hb = threading.Thread(target=beat, daemon=True, name=f"heartbeat-{job['id']}")
        hb.start()
        log.info("job %s started: run %s %s", job["id"], job["run_id"], job["kind"])
        try:
            state, error = self.pipeline.run_job(job, cancel)
        finally:
            done.set()
        if not self.queue.finish(job["id"], self.id, state, error):
            log.warning("job %s finished after its lease expired; outcome %s not recorded", job["id"], state)
        log.info("job %s %s", job["id"], state)

    def run_forever(self) -> None:
        log.info("worker %s started (%d slots)", self.id, self.slots)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - e.g. database briefly locked; try again next poll
                log.exception("worker loop error")
            self._stop.wait(self.poll_s)

    def start(self) -> "Worker":
        self.thread = threading.Thread(target=self.run_forever, daemon=True, name="autotest-worker")
        self.thread.start()
        return self

    def stop(self, grace_s: float | None = None) -> None:
        """Stop claiming; let running jobs finish within the grace period, then cancel them."""
        grace = float(os.getenv("AUTOTEST_WORKER_GRACE_S", "30")) if grace_s is None else grace_s
        self._stop.set()
        deadline = time.monotonic() + grace
        # The loop may be part-way through a tick: a job it has just claimed is registered in _running only
        # when that tick ends. Wait for the loop first, or such a job would be neither awaited nor cancelled.
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(max(5.0, grace))
        with self._lock:
            running = dict(self._running)
        for t, _ in list(running.values()):
            t.join(max(0.0, deadline - time.monotonic()))
        for job_id, (t, cancel) in running.items():
            if t.is_alive():
                log.warning("cancelling job %s: worker shutting down", job_id)
                cancel.reason = "because the worker shut down"  # type: ignore[attr-defined]
                cancel.set()
                t.join(30)

    def busy(self) -> int:
        return sum(t.is_alive() for t, _ in self._running.values())


def main() -> int:
    from .config import get_settings
    from .db import Store
    from .logs import configure_logging
    from .sessions import SessionManager, SessionVault

    configure_logging()
    settings = get_settings()
    db_path = settings.data_dir / "autotest.sqlite3"
    store = Store(db_path)
    sessions = SessionManager(db_path, SessionVault(settings.data_dir / "sessions"))
    worker = Worker(Pipeline(settings, store, sessions))
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    worker.start()
    stop.wait()
    log.info("worker %s shutting down", worker.id)
    worker.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
