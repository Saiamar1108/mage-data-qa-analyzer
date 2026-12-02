"""SQLite persistence for run identity and stage progress, never case payloads."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from src.qa_analyst.pipeline.models import (
    DuplicateActiveRunError,
    PipelineRunStatus,
    PipelineStage,
    PipelineRunStoreError,
    StageStatus,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PipelineRunStore:
    """Record execution metadata in SQLite with active-run deduplication.

    The database contains hashes, stage counts, and safe status messages only.
    Source rows, prompts, generated suggestions, and workbook cell values are
    intentionally kept out of this store.
    """

    def __init__(self, database_path: Path = Path("output/pipeline_runs.sqlite3")) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._connect() as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("""CREATE TABLE IF NOT EXISTS pipeline_runs (
                    run_id TEXT PRIMARY KEY,
                    source_fingerprint TEXT NOT NULL,
                    options_fingerprint TEXT NOT NULL,
                    source_filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT,
                    summary_json TEXT NOT NULL DEFAULT '{}'
                )""")
                db.execute("""CREATE TABLE IF NOT EXISTS pipeline_stages (
                    run_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    input_count INTEGER,
                    output_count INTEGER,
                    message TEXT,
                    error_category TEXT,
                    PRIMARY KEY (run_id, stage),
                    FOREIGN KEY (run_id) REFERENCES pipeline_runs(run_id)
                )""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_pipeline_active_source_options
                    ON pipeline_runs(source_fingerprint, options_fingerprint)
                    WHERE status='Running'""")
        except sqlite3.Error as exc:
            raise PipelineRunStoreError("Could not initialize the pipeline run store.") from exc

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=30, isolation_level="DEFERRED")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def start_run(
        self,
        source_fingerprint: str,
        options_fingerprint: str,
        source_filename: str,
        *,
        stale_after_seconds: int,
        run_id: str | None = None,
    ) -> tuple[str, str]:
        """Create a run, first marking old matching active work Interrupted."""
        if stale_after_seconds < 1:
            raise ValueError("stale_after_seconds must be positive.")
        identifier = run_id or str(uuid4())
        now = datetime.now(timezone.utc)
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                active = db.execute(
                    "SELECT run_id, started_at FROM pipeline_runs WHERE source_fingerprint=? AND options_fingerprint=? AND status=?",
                    (source_fingerprint, options_fingerprint, PipelineRunStatus.RUNNING.value),
                ).fetchone()
                if active:
                    try:
                        started = datetime.fromisoformat(active["started_at"])
                    except ValueError:
                        started = now
                    if now - started > timedelta(seconds=stale_after_seconds):
                        updated = now.isoformat()
                        db.execute(
                            "UPDATE pipeline_runs SET status=?, updated_at=?, finished_at=? WHERE run_id=? AND status=?",
                            (PipelineRunStatus.INTERRUPTED.value, updated, updated, active["run_id"], PipelineRunStatus.RUNNING.value),
                        )
                        db.execute(
                            "UPDATE pipeline_stages SET status=?, finished_at=?, message=? WHERE run_id=? AND status=?",
                            (StageStatus.FAILED.value, updated, "Run was interrupted before this stage completed.", active["run_id"], StageStatus.RUNNING.value),
                        )
                    else:
                        raise DuplicateActiveRunError("An identical pipeline run is already active.")
                db.execute(
                    "INSERT INTO pipeline_runs(run_id, source_fingerprint, options_fingerprint, source_filename, status, started_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (identifier, source_fingerprint, options_fingerprint, Path(source_filename).name,
                     PipelineRunStatus.RUNNING.value, now.isoformat(), now.isoformat()),
                )
                for stage in PipelineStage:
                    db.execute(
                        "INSERT INTO pipeline_stages(run_id, stage, status) VALUES (?, ?, ?)",
                        (identifier, stage.value, StageStatus.PENDING.value),
                    )
            return identifier, now.isoformat()
        except DuplicateActiveRunError:
            raise
        except sqlite3.IntegrityError as exc:
            raise DuplicateActiveRunError("A matching pipeline run is already active or the run ID already exists.") from exc
        except sqlite3.Error as exc:
            raise PipelineRunStoreError("Could not create the pipeline run record.") from exc

    def start_stage(self, run_id: str, stage: PipelineStage) -> str:
        now = _now()
        self._update_stage(run_id, stage, StageStatus.RUNNING, started_at=now, finished_at=None,
                           input_count=None, output_count=None, message=None, error_category=None)
        return now

    def finish_stage(
        self,
        run_id: str,
        stage: PipelineStage,
        status: StageStatus,
        *,
        input_count: int | None = None,
        output_count: int | None = None,
        message: str | None = None,
        error_category: str | None = None,
    ) -> str:
        now = _now()
        self._update_stage(run_id, stage, status, finished_at=now, input_count=input_count,
                           output_count=output_count, message=message, error_category=error_category)
        return now

    def _update_stage(self, run_id: str, stage: PipelineStage, status: StageStatus, **fields) -> None:
        assignments = ["status=?"]
        values: list[object] = [status.value]
        for name, value in fields.items():
            assignments.append(f"{name}=?")
            values.append(value)
        values.extend((run_id, stage.value))
        try:
            with self._connect() as db:
                cursor = db.execute(
                    f"UPDATE pipeline_stages SET {', '.join(assignments)} WHERE run_id=? AND stage=?",
                    values,
                )
                if cursor.rowcount != 1:
                    raise PipelineRunStoreError("Pipeline stage record was not found.")
                db.execute("UPDATE pipeline_runs SET updated_at=? WHERE run_id=?", (_now(), run_id))
        except PipelineRunStoreError:
            raise
        except sqlite3.Error as exc:
            raise PipelineRunStoreError("Could not update pipeline stage progress.") from exc

    def finish_run(self, run_id: str, status: PipelineRunStatus, summary: dict) -> str:
        if status is PipelineRunStatus.RUNNING:
            raise ValueError("A finished run cannot retain Running status.")
        now = _now()
        try:
            serialized = json.dumps(summary, ensure_ascii=False, allow_nan=False, sort_keys=True)
            with self._connect() as db:
                cursor = db.execute(
                    "UPDATE pipeline_runs SET status=?, updated_at=?, finished_at=?, summary_json=? WHERE run_id=? AND status=?",
                    (status.value, now, now, serialized, run_id, PipelineRunStatus.RUNNING.value),
                )
                if cursor.rowcount != 1:
                    raise PipelineRunStoreError("Active pipeline run record was not found.")
            return now
        except (TypeError, ValueError) as exc:
            raise PipelineRunStoreError("Pipeline summary was not safe JSON data.") from exc
        except PipelineRunStoreError:
            raise
        except sqlite3.Error as exc:
            raise PipelineRunStoreError("Could not finish the pipeline run record.") from exc

    def get_run(self, run_id: str) -> dict:
        try:
            with self._connect() as db:
                run = db.execute("SELECT * FROM pipeline_runs WHERE run_id=?", (run_id,)).fetchone()
                if run is None:
                    raise KeyError(run_id)
                stages = db.execute(
                    "SELECT stage,status,started_at,finished_at,input_count,output_count,message,error_category FROM pipeline_stages WHERE run_id=? ORDER BY rowid",
                    (run_id,),
                ).fetchall()
            return {
                "run_id": run["run_id"], "source_fingerprint": run["source_fingerprint"],
                "options_fingerprint": run["options_fingerprint"], "source_filename": run["source_filename"],
                "status": run["status"], "started_at": run["started_at"], "updated_at": run["updated_at"],
                "finished_at": run["finished_at"], "summary": json.loads(run["summary_json"]),
                "stages": [dict(row) for row in stages],
            }
        except KeyError:
            raise
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            raise PipelineRunStoreError("Could not read pipeline run metadata.") from exc
