"""Versioned schema migrations for the SQLite store.

Each migration runs once, inside one ``BEGIN IMMEDIATE`` transaction together with its row in
``schema_migrations``. A failed migration is rolled back completely and the server does not start on a
half-migrated database. ``BEGIN IMMEDIATE`` also serialises two processes (API + worker) that start at the
same time: the second waits, then sees the migration already applied.

Migration 1 is the baseline. It also upgrades databases created by the first prototype, which had no
version table and added columns ad hoc.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _m1_baseline(db: sqlite3.Connection) -> None:
    for stmt in (
        """CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, stage TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '', error TEXT, ai_mode TEXT NOT NULL, max_screens INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT)""",
        "CREATE TABLE IF NOT EXISTS screens (run_id INTEGER NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,"
        " PRIMARY KEY (run_id, id))",
        "CREATE TABLE IF NOT EXISTS test_cases (run_id INTEGER NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,"
        " PRIMARY KEY (run_id, id))",
        "CREATE TABLE IF NOT EXISTS results (run_id INTEGER NOT NULL, test_case_id TEXT NOT NULL,"
        " data TEXT NOT NULL, PRIMARY KEY (run_id, test_case_id))",
        """CREATE TABLE IF NOT EXISTS auth_sessions (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, origin TEXT NOT NULL, login_url TEXT NOT NULL,
            status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL, saved_at TEXT,
            cookie_count INTEGER, origin_count INTEGER)""",
    ):
        db.execute(stmt)
    cols = _columns(db, "runs")
    if "session_id" not in cols:
        db.execute("ALTER TABLE runs ADD COLUMN session_id TEXT")
    if "options" not in cols:
        db.execute("ALTER TABLE runs ADD COLUMN options TEXT")


def _m2_audit_log(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, action TEXT NOT NULL, target TEXT,
        outcome TEXT NOT NULL, detail TEXT, ip TEXT, request_id TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS audit_at ON audit_log (id)")


def _m3_jobs(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, kind TEXT NOT NULL
            CHECK (kind IN ('discover', 'execute')),
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
        prev_stage TEXT, attempts INTEGER NOT NULL DEFAULT 0, worker_id TEXT, cancel_requested INTEGER NOT NULL
            DEFAULT 0, created_at TEXT NOT NULL, started_at TEXT, heartbeat_at TEXT, lease_until TEXT,
        finished_at TEXT, error TEXT)""")
    db.execute("CREATE INDEX jobs_state ON jobs (state, id)")
    # one queued/running job per run: a run is never processed by two workers
    db.execute("CREATE UNIQUE INDEX jobs_one_active ON jobs (run_id) WHERE state IN ('queued', 'running')")


def _m4_credentials(db: sqlite3.Connection) -> None:
    # Values live encrypted in the vault; this table holds names and field names only.
    db.execute("""CREATE TABLE credentials (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, purpose TEXT NOT NULL, origin TEXT, login_url TEXT,
        fields TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_used_at TEXT)""")
    db.execute("CREATE UNIQUE INDEX credentials_name ON credentials (lower(name))")
    db.execute("ALTER TABLE auth_sessions ADD COLUMN credential_id TEXT")


def _m5_run_connections(db: sqlite3.Connection) -> None:
    # forms that need connection details and the credential linked to each (ids and field names only)
    db.execute("ALTER TABLE runs ADD COLUMN connections TEXT")


def _m6_run_version(db: sqlite3.Connection) -> None:
    # raised by every change to a run or its screens, cases and results: GET /api/runs/{id} answers 304 when the
    # page already has this version, instead of rebuilding a response of several MB every 1.5 s
    db.execute("ALTER TABLE runs ADD COLUMN version INTEGER NOT NULL DEFAULT 0")


def _m7_schedules(db: sqlite3.Connection) -> None:
    # scheduled runs (app/scheduler.py): what to run, when, and what the last one found
    db.execute("""CREATE TABLE schedules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, kind TEXT NOT NULL, enabled INTEGER NOT NULL,
        cadence TEXT NOT NULL, config TEXT NOT NULL, next_run_at TEXT, last_run_at TEXT, last_run_id INTEGER,
        last_outcome TEXT, pending TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE monitor_state (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)""")


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "baseline", _m1_baseline),
    (2, "audit_log", _m2_audit_log),
    (3, "jobs", _m3_jobs),
    (4, "credentials", _m4_credentials),
    (5, "run_connections", _m5_run_connections),
    (6, "run_version", _m6_run_version),
    (7, "schedules", _m7_schedules),
]
LATEST = MIGRATIONS[-1][0]


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")
    return db


def current_version(path: Path) -> int:
    db = connect(path)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone():
            return 0
        return int(db.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0])
    finally:
        db.close()


def migrate(path: Path) -> list[int]:
    """Apply pending migrations; returns the versions applied by this call."""
    applied: list[int] = []
    db = connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")  # readers do not block the writer
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                   " applied_at TEXT NOT NULL)")
        for version, name, fn in MIGRATIONS:
            db.execute("BEGIN IMMEDIATE")
            try:
                if db.execute("SELECT 1 FROM schema_migrations WHERE version=?", (version,)).fetchone():
                    db.execute("ROLLBACK")
                    continue
                fn(db)
                db.execute("INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                           (version, name, _now()))
                db.execute("COMMIT")
                applied.append(version)
            except Exception:
                db.execute("ROLLBACK")
                raise
    finally:
        db.close()
    return applied


if __name__ == "__main__":  # python -m app.migrations: apply pending migrations to the configured database
    from .config import get_settings

    done = migrate(get_settings().data_dir / "autotest.sqlite3")
    print(f"Applied migrations: {done or 'none (up to date)'}")
