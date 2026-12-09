"""Persistent job queue in the application database (no Redis/Celery).

A job is one pipeline stage for one run: ``discover`` (explore + generate) or ``execute`` (build + run +
report). Workers claim jobs atomically (``BEGIN IMMEDIATE``) and hold a *lease* that they renew with a
heartbeat. Rules:

* At most one queued/running job per run (unique partial index), so a run is never processed twice.
* At most ``max_running`` jobs run at once across **all** workers. The limit is enforced in the claim
  transaction, not in process memory.
* A job whose lease expired (its worker crashed, was killed, or the machine restarted) is marked
  **failed**, never silently retried. A second execution could repeat approved server writes, and a
  half-finished run must not look complete.
* Cancellation: a queued job is cancelled at once. A running job gets ``cancel_requested``; its worker
  sees it on the next heartbeat, stops at the next checkpoint and kills the browser/test processes.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .migrations import connect, migrate

ACTIVE = ("queued", "running")
LEASE_S = int(os.getenv("AUTOTEST_JOB_LEASE_S", "60"))


class JobCancelled(Exception):
    """Raised inside a job when the user cancelled it."""


class QueueFull(RuntimeError):
    pass


class RunBusy(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def worker_id() -> str:
    return f"{os.uname().nodename}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class JobQueue:
    def __init__(self, path: Path, max_running: int | None = None, max_queued: int | None = None) -> None:
        self.path = path
        self.max_running = max_running or int(os.getenv("AUTOTEST_MAX_CONCURRENT_RUNS", "2"))
        self.max_queued = max_queued or int(os.getenv("AUTOTEST_MAX_QUEUED_JOBS", "20"))
        migrate(path)

    def _db(self) -> sqlite3.Connection:
        return connect(self.path)

    # ---- producer side ------------------------------------------------------------
    def enqueue(self, run_id: int, kind: str, prev_stage: str | None = None) -> int:
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            queued = db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
            if queued >= self.max_queued:
                db.execute("ROLLBACK")
                raise QueueFull(f"{queued} jobs are already waiting; try again when some have finished.")
            try:
                cur = db.execute("INSERT INTO jobs (run_id, kind, state, prev_stage, created_at)"
                                 " VALUES (?, ?, 'queued', ?, ?)", (run_id, kind, prev_stage, _iso(_now())))
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                raise RunBusy("This run already has a queued or running job.") from None
            db.execute("COMMIT")
            return int(cur.lastrowid)
        finally:
            db.close()

    def request_cancel(self, run_id: int) -> dict[str, Any] | None:
        """Returns the job as it was (None if the run had no active job)."""
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM jobs WHERE run_id=? AND state IN ('queued','running')",
                             (run_id,)).fetchone()
            if not job:
                db.execute("ROLLBACK")
                return None
            if job["state"] == "queued":
                db.execute("UPDATE jobs SET state='cancelled', finished_at=?, error='Cancelled before it started'"
                           " WHERE id=?", (_iso(_now()), job["id"]))
            else:
                db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job["id"],))
            db.execute("COMMIT")
            return dict(job)
        finally:
            db.close()

    # ---- worker side ------------------------------------------------------------
    def claim(self, worker: str) -> dict[str, Any] | None:
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            running = db.execute("SELECT COUNT(*) FROM jobs WHERE state='running'").fetchone()[0]
            if running >= self.max_running:
                db.execute("ROLLBACK")
                return None
            job = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
            if not job:
                db.execute("ROLLBACK")
                return None
            now = _now()
            db.execute("UPDATE jobs SET state='running', worker_id=?, started_at=?, heartbeat_at=?, lease_until=?,"
                       " attempts=attempts+1 WHERE id=?",
                       (worker, _iso(now), _iso(now), _iso(now + timedelta(seconds=LEASE_S)), job["id"]))
            db.execute("COMMIT")
            return {**dict(job), "state": "running", "worker_id": worker}
        finally:
            db.close()

    def heartbeat(self, job_id: int, worker: str) -> bool:
        """Renew the lease. Returns True when cancellation was requested, or when this worker lost the job
        (its lease expired and it was failed): either way the worker must stop."""
        db = self._db()
        try:
            now = _now()
            cur = db.execute("UPDATE jobs SET heartbeat_at=?, lease_until=? WHERE id=? AND worker_id=?"
                             " AND state='running'",
                             (_iso(now), _iso(now + timedelta(seconds=LEASE_S)), job_id, worker))
            if cur.rowcount == 0:
                return True
            row = db.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
            return bool(row["cancel_requested"])
        finally:
            db.close()

    def cancel_requested(self, job_id: int) -> bool:
        db = self._db()
        try:
            row = db.execute("SELECT cancel_requested, state FROM jobs WHERE id=?", (job_id,)).fetchone()
            return bool(row and (row["cancel_requested"] or row["state"] != "running"))
        finally:
            db.close()

    def finish(self, job_id: int, worker: str, state: str, error: str | None = None) -> bool:
        """Record the outcome. False if the job is no longer this worker's (lease expired meanwhile)."""
        db = self._db()
        try:
            cur = db.execute("UPDATE jobs SET state=?, error=?, finished_at=? WHERE id=? AND worker_id=?"
                             " AND state='running'", (state, error, _iso(_now()), job_id, worker))
            return cur.rowcount > 0
        finally:
            db.close()

    def expire_leases(self) -> list[dict[str, Any]]:
        """Fail running jobs whose worker stopped renewing the lease. Returns the jobs that were failed."""
        db = self._db()
        try:
            db.execute("BEGIN IMMEDIATE")
            rows = [dict(r) for r in db.execute("SELECT * FROM jobs WHERE state='running' AND lease_until < ?",
                                                (_iso(_now()),))]
            for r in rows:
                db.execute("UPDATE jobs SET state='failed', finished_at=?, error=? WHERE id=?",
                           (_iso(_now()), "The worker stopped responding (crash, kill or restart); the job was "
                            "not retried automatically.", r["id"]))
            db.execute("COMMIT")
            return rows
        finally:
            db.close()

    # ---- queries ----------------------------------------------------------------
    def active(self, run_id: int) -> dict[str, Any] | None:
        db = self._db()
        try:
            row = db.execute("SELECT * FROM jobs WHERE run_id=? AND state IN ('queued','running')",
                             (run_id,)).fetchone()
            if not row:
                return None
            job = dict(row)
            if job["state"] == "queued":
                job["position"] = db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued' AND id<=?",
                                             (job["id"],)).fetchone()[0]
            return job
        finally:
            db.close()

    def active_run_ids(self) -> set[int]:
        db = self._db()
        try:
            return {r[0] for r in db.execute("SELECT run_id FROM jobs WHERE state IN ('queued','running')")}
        finally:
            db.close()

    def history(self, run_id: int) -> list[dict[str, Any]]:
        db = self._db()
        try:
            return [dict(r) for r in db.execute("SELECT id, kind, state, attempts, created_at, started_at,"
                                                " finished_at, error, worker_id FROM jobs WHERE run_id=? ORDER BY id",
                                                (run_id,))]
        finally:
            db.close()

    def oldest_queued_age_s(self) -> float | None:
        """Seconds the oldest queued job has waited, or None when nothing is queued."""
        db = self._db()
        try:
            row = db.execute("SELECT MIN(created_at) FROM jobs WHERE state='queued'").fetchone()
        finally:
            db.close()
        if not row or not row[0]:
            return None
        try:
            from datetime import datetime, timezone
            created = datetime.fromisoformat(row[0])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - created).total_seconds()
        except ValueError:
            return None

    def stats(self) -> dict[str, int]:
        db = self._db()
        try:
            counts = {r[0]: r[1] for r in db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state")}
            return {"queued": counts.get("queued", 0), "running": counts.get("running", 0),
                    "max_running": self.max_running, "max_queued": self.max_queued}
        finally:
            db.close()
