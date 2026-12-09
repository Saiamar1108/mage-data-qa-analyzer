"""Tiny SQLite store. JSON columns keep the schema small for the prototype; the schema itself is versioned
in migrations.py."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .migrations import migrate
from .models import RunStage, Screen, TestCase, TestResult


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bump(db: sqlite3.Connection, run_id: int) -> None:
    """A change to the run or its screens, cases or results: a new version for conditional GETs."""
    db.execute("UPDATE runs SET version = version + 1 WHERE id=?", (run_id,))


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        migrate(path)

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        db.row_factory = sqlite3.Row
        return db

    def fail_orphaned_runs(self, active_run_ids: set[int], older_than_s: int) -> list[int]:
        """Runs shown as in progress that no queued/running job will ever finish (for example left by an older
        version that ran stages in memory). Runs touched in the last ``older_than_s`` seconds are left alone:
        a run is created a moment before its job is enqueued."""
        active = [RunStage.QUEUED, RunStage.EXPLORING, RunStage.GENERATING, RunStage.BUILDING,
                  RunStage.EXECUTING, RunStage.REPORTING]
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=older_than_s)).isoformat(timespec="seconds")
        with self._lock, self._conn() as db:
            rows = db.execute(f"SELECT id FROM runs WHERE stage IN ({','.join('?' * len(active))}) AND updated_at < ?",
                              (*[s.value for s in active], cutoff)).fetchall()
            orphans = [r["id"] for r in rows if r["id"] not in active_run_ids]
            for run_id in orphans:
                db.execute("UPDATE runs SET stage=?, error=?, updated_at=?, version = version + 1 WHERE id=?",
                           (RunStage.FAILED.value, "Interrupted: no worker is processing this run; start it again.",
                            _now(), run_id))
            return orphans

    # ---- runs -------------------------------------------------------------
    def create_run(self, url: str, ai_mode: str, max_screens: int, session_id: str | None = None,
                   options: dict[str, Any] | None = None) -> int:
        with self._lock, self._conn() as db:
            cur = db.execute(
                "INSERT INTO runs (url, stage, ai_mode, max_screens, created_at, updated_at, session_id, options)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (url, RunStage.QUEUED.value, ai_mode, max_screens, _now(), _now(), session_id,
                 json.dumps(options or {})),
            )
            return int(cur.lastrowid)

    def set_stage(self, run_id: int, stage: RunStage, message: str = "", error: str | None = None) -> None:
        with self._lock, self._conn() as db:
            db.execute(
                "UPDATE runs SET stage=?, message=?, error=?, updated_at=?, version = version + 1 WHERE id=?",
                (stage.value, message, error, _now(), run_id),
            )

    def set_summary(self, run_id: int, summary: dict[str, Any]) -> None:
        with self._lock, self._conn() as db:
            db.execute("UPDATE runs SET summary=?, updated_at=?, version = version + 1 WHERE id=?",
                       (json.dumps(summary), _now(), run_id))

    def merge_options(self, run_id: int, extra: dict[str, Any]) -> None:
        with self._lock, self._conn() as db:
            row = db.execute("SELECT options FROM runs WHERE id=?", (run_id,)).fetchone()
            options = json.loads(row["options"]) if row and row["options"] else {}
            options.update(extra)
            db.execute("UPDATE runs SET options=?, version = version + 1 WHERE id=?", (json.dumps(options), run_id))

    def set_connections(self, run_id: int, forms: list[dict[str, Any]]) -> None:
        with self._lock, self._conn() as db:
            db.execute("UPDATE runs SET connections=?, version = version + 1 WHERE id=?", (json.dumps(forms), run_id))

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self._conn() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return _run_dict(row) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as db:
            rows = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [_run_dict(r) for r in rows]

    def ping(self) -> None:
        with self._conn() as db:
            db.execute("SELECT 1 FROM runs LIMIT 1").fetchall()

    # ---- screens ----------------------------------------------------------
    def save_screens(self, run_id: int, screens: list[Screen]) -> None:
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM screens WHERE run_id=?", (run_id,))
            db.executemany("INSERT INTO screens (run_id, id, data) VALUES (?, ?, ?)",
                           [(run_id, s.id, s.model_dump_json()) for s in screens])
            _bump(db, run_id)

    def get_screens(self, run_id: int) -> list[Screen]:
        with self._conn() as db:
            rows = db.execute("SELECT data FROM screens WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        return [Screen.model_validate_json(r["data"]) for r in rows]

    # ---- test cases -------------------------------------------------------
    def save_test_cases(self, run_id: int, cases: list[TestCase]) -> None:
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM test_cases WHERE run_id=?", (run_id,))
            db.executemany("INSERT INTO test_cases (run_id, id, data) VALUES (?, ?, ?)",
                           [(run_id, c.id, c.model_dump_json()) for c in cases])
            _bump(db, run_id)

    def upsert_test_case(self, run_id: int, case: TestCase) -> None:
        self.upsert_test_cases(run_id, [case])

    def upsert_test_cases(self, run_id: int, cases: list[TestCase]) -> None:
        """Insert or replace several cases in one transaction (one commit, not one per case)."""
        with self._lock, self._conn() as db:
            db.executemany("INSERT OR REPLACE INTO test_cases (run_id, id, data) VALUES (?, ?, ?)",
                           [(run_id, c.id, c.model_dump_json()) for c in cases])
            _bump(db, run_id)

    def delete_test_cases(self, run_id: int, case_ids: list[str]) -> None:
        with self._lock, self._conn() as db:
            db.executemany("DELETE FROM test_cases WHERE run_id=? AND id=?", [(run_id, c) for c in case_ids])
            db.executemany("DELETE FROM results WHERE run_id=? AND test_case_id=?", [(run_id, c) for c in case_ids])
            _bump(db, run_id)

    def get_test_cases(self, run_id: int) -> list[TestCase]:
        with self._conn() as db:
            rows = db.execute("SELECT data FROM test_cases WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        return [TestCase.model_validate_json(r["data"]) for r in rows]

    # ---- results ----------------------------------------------------------
    def save_results(self, run_id: int, results: list[TestResult]) -> None:
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM results WHERE run_id=?", (run_id,))
            db.executemany("INSERT INTO results (run_id, test_case_id, data) VALUES (?, ?, ?)",
                           [(run_id, r.test_case_id, r.model_dump_json()) for r in results])
            _bump(db, run_id)

    def get_results(self, run_id: int) -> list[TestResult]:
        with self._conn() as db:
            rows = db.execute("SELECT data FROM results WHERE run_id=? ORDER BY test_case_id",
                              (run_id,)).fetchall()
        return [TestResult.model_validate_json(r["data"]) for r in rows]


def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["summary"] = json.loads(data["summary"]) if data.get("summary") else None
    data["options"] = json.loads(data["options"]) if data.get("options") else {}
    data["connections"] = json.loads(data["connections"]) if data.get("connections") else []
    return data


class AuditLog:
    """Append-only record of state-changing API actions (run started, cases edited, execution, login-session
    changes) and refused requests. ``detail`` holds ids, counts and reasons only, never secrets."""

    def __init__(self, path: Path) -> None:
        self.path = path
        migrate(path)

    def record(self, action: str, *, target: str | None = None, outcome: str = "ok",
               detail: dict[str, Any] | None = None, ip: str | None = None, request_id: str | None = None) -> None:
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("INSERT INTO audit_log (at, action, target, outcome, detail, ip, request_id)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (_now(), action, target, outcome, json.dumps(detail) if detail else None, ip, request_id))

    def list(self, limit: int = 200) -> list[dict[str, Any]]:
        with sqlite3.connect(self.path, timeout=30) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]
