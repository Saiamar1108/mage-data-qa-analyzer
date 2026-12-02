"""Screen-oriented batching, response caching, and resumable AI progress."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
from typing import Callable, Sequence


@dataclass(frozen=True)
class ScreenBatchInput:
    """Screen context and per-case serialized input records."""

    screen_key: str
    records: tuple[str, ...]


@dataclass(frozen=True)
class BatchManagerConfig:
    """Persistent progress/cache settings and bounded batch limits."""

    database_path: Path = Path("output/ai_progress.sqlite3")
    max_records_per_batch: int = 50
    max_batches_per_run: int = 500
    cache_responses: bool = True
    cache_version: str = "1"

    def __post_init__(self) -> None:
        if self.max_records_per_batch < 1:
            raise ValueError("max_records_per_batch must be positive")
        if self.max_batches_per_run < 1:
            raise ValueError("max_batches_per_run must be positive")


@dataclass(frozen=True)
class BatchResult:
    run_id: str
    task_id: str
    screen_key: str
    batch_index: int
    response: str
    from_cache: bool


class AIBatchLimitError(ValueError):
    """Raised when a run exceeds its configured API request budget."""


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AIBatchManager:
    """Execute screen batches with durable checkpoints and optional caching.

    Only hashes of submitted records are stored. Returned AI response text is
    persisted so completed work survives interruption; protect the SQLite file
    as local analysis data and place it in an ignored, access-controlled path.
    """

    def __init__(self, config: BatchManagerConfig | None = None) -> None:
        self.config = config or BatchManagerConfig()
        self.config.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.config.database_path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS batch_progress (
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    input_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response TEXT,
                    error_type TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, task_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS response_cache (
                    cache_key TEXT PRIMARY KEY,
                    response TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )

    def run(
        self,
        screens: Sequence[ScreenBatchInput],
        worker: Callable[[str, tuple[str, ...]], str],
        *,
        model: str,
        operation: str,
        run_id: str | None = None,
    ) -> tuple[BatchResult, ...]:
        """Run bounded per-screen chunks and reuse completed/cache entries.

        A task left `running` by process termination is retried on resume. A
        task marked complete is reused only if its input hash still matches.
        Any worker exception is propagated after a safe failure checkpoint.
        """
        if not model.strip() or not operation.strip():
            raise ValueError("model and operation are required")
        screen_keys = [screen.screen_key for screen in screens]
        if len(screen_keys) != len(set(screen_keys)):
            raise ValueError("screen_key values must be unique within a run")
        run_id = run_id or _sha256("\n".join(
            f"{screen.screen_key}:{_sha256(chr(0).join(screen.records))}"
            for screen in screens
        ))[:24]
        tasks: list[tuple[str, str, int, tuple[str, ...], str, str]] = []
        for screen in screens:
            chunks = [screen.records[i : i + self.config.max_records_per_batch]
                      for i in range(0, len(screen.records), self.config.max_records_per_batch)]
            for batch_index, chunk in enumerate(chunks):
                screen_hash = _sha256(screen.screen_key)[:16]
                task_id = f"{screen_hash}:{batch_index}"
                cache_material = "\0".join((model, operation, self.config.cache_version, screen.screen_key, *chunk))
                input_hash = _sha256(cache_material)
                cache_key = input_hash
                tasks.append((task_id, screen.screen_key, batch_index, tuple(chunk), input_hash, cache_key))

        db = self._connect()
        try:
            completed_count = 0
            results: list[BatchResult] = []
            for task_id, screen_key, batch_index, chunk, input_hash, cache_key in tasks:
                row = db.execute(
                    "SELECT input_hash, status, response FROM batch_progress WHERE run_id=? AND task_id=?",
                    (run_id, task_id),
                ).fetchone()
                if row and row[0] == input_hash and row[1] == "completed" and row[2] is not None:
                    results.append(BatchResult(run_id, task_id, screen_key, batch_index, row[2], True))
                    continue

                cached = None
                if self.config.cache_responses:
                    cached_row = db.execute("SELECT response FROM response_cache WHERE cache_key=?", (cache_key,)).fetchone()
                    cached = cached_row[0] if cached_row else None
                if cached is not None:
                    response = cached
                    from_cache = True
                else:
                    from_cache = False
                    completed_count += 1
                    if completed_count > self.config.max_batches_per_run:
                        raise AIBatchLimitError(
                            f"Run exceeds the configured limit of {self.config.max_batches_per_run} API batches."
                        )
                    self._save_progress(db, run_id, task_id, input_hash, "running", None, None)
                    try:
                        response = worker(screen_key, chunk)
                        if not isinstance(response, str) or not response.strip():
                            raise ValueError("AI batch returned an empty response")
                    except Exception as exc:
                        self._save_progress(db, run_id, task_id, input_hash, "failed", None, type(exc).__name__)
                        raise
                    if self.config.cache_responses:
                        db.execute(
                            "INSERT OR REPLACE INTO response_cache(cache_key, response, created_at) VALUES (?, ?, ?)",
                            (cache_key, response, datetime.now(timezone.utc).isoformat()),
                        )
                self._save_progress(db, run_id, task_id, input_hash, "completed", response, None)
                results.append(BatchResult(run_id, task_id, screen_key, batch_index, response, from_cache))
            return tuple(results)
        finally:
            db.close()

    @staticmethod
    def _save_progress(
        db: sqlite3.Connection,
        run_id: str,
        task_id: str,
        input_hash: str,
        status: str,
        response: str | None,
        error_type: str | None,
    ) -> None:
        db.execute(
            "INSERT OR REPLACE INTO batch_progress(run_id, task_id, input_hash, status, response, error_type, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, task_id, input_hash, status, response, error_type, datetime.now(timezone.utc).isoformat()),
        )
        db.commit()
