"""Tiny SQLite store. JSON columns keep the schema small for the prototype."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import RunStage, Screen, TestCase, TestResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    stage TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    error TEXT,
    ai_mode TEXT NOT NULL,
    max_screens INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS screens (
    run_id INTEGER NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (run_id, id)
);
CREATE TABLE IF NOT EXISTS test_cases (
    run_id INTEGER NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (run_id, id)
);
CREATE TABLE IF NOT EXISTS results (
    run_id INTEGER NOT NULL,
    test_case_id TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (run_id, test_case_id)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        with self._conn() as db:
            db.executescript(_SCHEMA)
            columns = {r["name"] for r in db.execute("PRAGMA table_info(runs)")}
            if "session_id" not in columns:  # migration for databases from the first prototype
                db.execute("ALTER TABLE runs ADD COLUMN session_id TEXT")

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        db.row_factory = sqlite3.Row
        return db

    def fail_interrupted_runs(self) -> int:
        """Runs left in an active stage by a previous server process can never finish."""
        active = [RunStage.QUEUED, RunStage.EXPLORING, RunStage.GENERATING, RunStage.BUILDING,
                  RunStage.EXECUTING, RunStage.REPORTING]
        with self._lock, self._conn() as db:
            cur = db.execute(
                f"UPDATE runs SET stage=?, error=?, updated_at=? WHERE stage IN ({','.join('?' * len(active))})",
                (RunStage.FAILED.value, "Interrupted by a server restart; start a new run.", _now(),
                 *[s.value for s in active]),
            )
            return cur.rowcount

    # ---- runs -------------------------------------------------------------
    def create_run(self, url: str, ai_mode: str, max_screens: int, session_id: str | None = None) -> int:
        with self._lock, self._conn() as db:
            cur = db.execute(
                "INSERT INTO runs (url, stage, ai_mode, max_screens, created_at, updated_at, session_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (url, RunStage.QUEUED.value, ai_mode, max_screens, _now(), _now(), session_id),
            )
            return int(cur.lastrowid)

    def set_stage(self, run_id: int, stage: RunStage, message: str = "", error: str | None = None) -> None:
        with self._lock, self._conn() as db:
            db.execute(
                "UPDATE runs SET stage=?, message=?, error=?, updated_at=? WHERE id=?",
                (stage.value, message, error, _now(), run_id),
            )

    def set_summary(self, run_id: int, summary: dict[str, Any]) -> None:
        with self._lock, self._conn() as db:
            db.execute("UPDATE runs SET summary=?, updated_at=? WHERE id=?",
                       (json.dumps(summary), _now(), run_id))

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        with self._conn() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return _run_dict(row) if row else None

    def list_runs(self) -> list[dict[str, Any]]:
        with self._conn() as db:
            rows = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 50").fetchall()
        return [_run_dict(r) for r in rows]

    # ---- screens ----------------------------------------------------------
    def save_screens(self, run_id: int, screens: list[Screen]) -> None:
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM screens WHERE run_id=?", (run_id,))
            db.executemany("INSERT INTO screens (run_id, id, data) VALUES (?, ?, ?)",
                           [(run_id, s.id, s.model_dump_json()) for s in screens])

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

    def upsert_test_case(self, run_id: int, case: TestCase) -> None:
        with self._lock, self._conn() as db:
            db.execute("INSERT OR REPLACE INTO test_cases (run_id, id, data) VALUES (?, ?, ?)",
                       (run_id, case.id, case.model_dump_json()))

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

    def get_results(self, run_id: int) -> list[TestResult]:
        with self._conn() as db:
            rows = db.execute("SELECT data FROM results WHERE run_id=? ORDER BY test_case_id",
                              (run_id,)).fetchall()
        return [TestResult.model_validate_json(r["data"]) for r in rows]


def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["summary"] = json.loads(data["summary"]) if data.get("summary") else None
    return data
