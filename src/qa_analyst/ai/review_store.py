"""Persistent, auditable review state and action storage."""

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4


class ReviewStatus(str, Enum):
    PENDING_REVIEW = "Pending Review"
    APPROVED = "Approved"
    REJECTED = "Rejected"
    NEEDS_CLARIFICATION = "Needs Clarification"


class ReviewStateError(ValueError):
    """Invalid or unavailable human review operation."""


@dataclass(frozen=True)
class ReviewRecord:
    finding_id: str
    finding_type: str
    content: dict[str, Any]
    status: ReviewStatus
    reviewer: str | None
    comment: str | None
    created_at: str
    updated_at: str
    module_name: str | None = None
    screen_name: str | None = None
    source_references: tuple[dict[str, Any], ...] = ()
    content_hash: str = ""


@dataclass(frozen=True)
class ReviewTransition:
    finding_id: str
    from_status: ReviewStatus
    to_status: ReviewStatus
    reviewer: str | None
    comment: str | None
    changed_at: str


@dataclass(frozen=True)
class ReviewEvent:
    """Append-only audit event for review creation, decisions, and comments."""

    event_id: int
    finding_id: str
    action_id: str
    event_type: str
    from_status: ReviewStatus | None
    to_status: ReviewStatus | None
    reviewer: str | None
    comment: str | None
    reason: str | None
    created_at: str


_ALLOWED_TRANSITIONS = {
    ReviewStatus.PENDING_REVIEW: {
        ReviewStatus.APPROVED,
        ReviewStatus.REJECTED,
        ReviewStatus.NEEDS_CLARIFICATION,
    },
    ReviewStatus.NEEDS_CLARIFICATION: {
        ReviewStatus.PENDING_REVIEW,
        ReviewStatus.APPROVED,
        ReviewStatus.REJECTED,
    },
    ReviewStatus.APPROVED: {ReviewStatus.NEEDS_CLARIFICATION},
    ReviewStatus.REJECTED: {ReviewStatus.NEEDS_CLARIFICATION},
}


class ReviewStore:
    """SQLite repository with explicit decisions and an append-only audit trail."""

    def __init__(self, database_path: Path = Path("output/ai_reviews.sqlite3")) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS reviews (
                    finding_id TEXT PRIMARY KEY,
                    finding_type TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reviewer TEXT,
                    comment TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS review_history (
                    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    finding_id TEXT NOT NULL,
                    from_status TEXT NOT NULL,
                    to_status TEXT NOT NULL,
                    reviewer TEXT,
                    comment TEXT,
                    changed_at TEXT NOT NULL,
                    FOREIGN KEY (finding_id) REFERENCES reviews(finding_id)
                )"""
            )
            self._migrate(db)
            db.execute(
                """CREATE TABLE IF NOT EXISTS review_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    finding_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT,
                    reviewer TEXT,
                    comment TEXT,
                    reason TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(finding_id, action_id),
                    FOREIGN KEY (finding_id) REFERENCES reviews(finding_id)
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_reviews_queue ON reviews(finding_type, status, module_name, screen_name)")
            db.execute("""CREATE TRIGGER IF NOT EXISTS prevent_review_payload_update
                BEFORE UPDATE OF finding_type, content_json, module_name, screen_name, source_references_json, content_hash, created_at
                ON reviews BEGIN SELECT RAISE(ABORT, 'review suggestion content is immutable'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS prevent_review_delete
                BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'review records are retained for audit'); END""")
            for table in ("review_history", "review_events"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS prevent_{table}_update
                    BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT, 'review audit history is append-only'); END""")
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS prevent_{table}_delete
                    BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, 'review audit history is append-only'); END""")

    @staticmethod
    def _migrate(db: sqlite3.Connection) -> None:
        """Add nullable searchable fields while preserving legacy review rows."""
        columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
        additions = {
            "module_name": "TEXT",
            "screen_name": "TEXT",
            "source_references_json": "TEXT NOT NULL DEFAULT '[]'",
            "content_hash": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE reviews ADD COLUMN {name} {declaration}")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def create_pending(
        self,
        finding_id: str,
        finding_type: str,
        content: dict[str, Any],
        *,
        module_name: str | None = None,
        screen_name: str | None = None,
        source_references: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    ) -> ReviewRecord:
        """Persist a new item as Pending Review; creation never approves it."""
        if not finding_id.strip() or not finding_type.strip():
            raise ValueError("finding_id and finding_type are required")
        try:
            serialized = json.dumps(content, ensure_ascii=False, allow_nan=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ValueError("review content must be finite JSON data") from exc
        refs_json = json.dumps(source_references, ensure_ascii=False, allow_nan=False, sort_keys=True)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO reviews(finding_id, finding_type, content_json, status, reviewer, comment, created_at, updated_at, module_name, screen_name, source_references_json, content_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (finding_id, finding_type, serialized, ReviewStatus.PENDING_REVIEW.value, None, None, now, now,
                     module_name, screen_name, refs_json, digest),
                )
                self._insert_event(db, finding_id, "created", None, ReviewStatus.PENDING_REVIEW, None, None, None)
        except sqlite3.IntegrityError as exc:
            raise ReviewStateError("A review item with this finding_id already exists.") from exc
        return self.get(finding_id)

    def register_pending(
        self,
        finding_id: str,
        finding_type: str,
        content: dict[str, Any],
        *,
        module_name: str | None = None,
        screen_name: str | None = None,
        source_references: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    ) -> ReviewRecord:
        """Idempotently register identical content; reject changed content under an existing ID."""
        try:
            return self.create_pending(
                finding_id, finding_type, content, module_name=module_name,
                screen_name=screen_name, source_references=source_references,
            )
        except ReviewStateError as exc:
            if "already exists" not in str(exc):
                raise
            existing = self.get(finding_id)
            serialized = json.dumps(content, ensure_ascii=False, allow_nan=False, sort_keys=True)
            digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            if existing.finding_type != finding_type or existing.content_hash != digest:
                raise ReviewStateError("The review item ID already exists with different immutable content.") from None
            return existing

    @staticmethod
    def _insert_event(
        db: sqlite3.Connection,
        finding_id: str,
        event_type: str,
        from_status: ReviewStatus | None,
        to_status: ReviewStatus | None,
        reviewer: str | None,
        comment: str | None,
        reason: str | None,
        action_id: str | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO review_events(finding_id, action_id, event_type, from_status, to_status, reviewer, comment, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (finding_id, action_id or str(uuid4()), event_type, from_status.value if from_status else None,
             to_status.value if to_status else None, reviewer, comment, reason, datetime.now(timezone.utc).isoformat()),
        )

    def get(self, finding_id: str) -> ReviewRecord:
        with self._connect() as db:
            row = db.execute("SELECT * FROM reviews WHERE finding_id=?", (finding_id,)).fetchone()
        if row is None:
            raise ReviewStateError("Review item was not found.")
        return ReviewRecord(
            finding_id=row["finding_id"],
            finding_type=row["finding_type"],
            content=json.loads(row["content_json"]),
            status=ReviewStatus(row["status"]),
            reviewer=row["reviewer"],
            comment=row["comment"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            module_name=row["module_name"],
            screen_name=row["screen_name"],
            source_references=tuple(json.loads(row["source_references_json"] or "[]")),
            content_hash=row["content_hash"] or hashlib.sha256(row["content_json"].encode("utf-8")).hexdigest(),
        )

    def list_records(
        self,
        status: ReviewStatus | None = None,
        *,
        finding_type: str | None = None,
        module_name: str | None = None,
        screen_name: str | None = None,
    ) -> tuple[ReviewRecord, ...]:
        clauses: list[str] = []
        params: list[str] = []
        for column, value in (("status", status.value if status else None), ("finding_type", finding_type),
                              ("module_name", module_name), ("screen_name", screen_name)):
            if value is not None:
                clauses.append(f"{column}=?")
                params.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as db:
            rows = db.execute(
                f"SELECT finding_id FROM reviews{where} ORDER BY created_at, finding_id", params
            ).fetchall()
        return tuple(self.get(row["finding_id"]) for row in rows)

    def transition(
        self,
        finding_id: str,
        status: ReviewStatus,
        *,
        reviewer: str | None = None,
        comment: str | None = None,
        reason: str | None = None,
        action_id: str | None = None,
    ) -> ReviewRecord:
        """Apply an explicit human decision and write an audit event."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM reviews WHERE finding_id=?", (finding_id,)).fetchone()
            if row is None:
                raise ReviewStateError("Review item was not found.")
            current = ReviewStatus(row["status"])
            if status not in _ALLOWED_TRANSITIONS[current]:
                raise ReviewStateError(f"Transition from {current.value} to {status.value} is not allowed.")
            db.execute(
                "UPDATE reviews SET status=?, reviewer=?, comment=?, updated_at=? WHERE finding_id=?",
                (status.value, reviewer, comment, now, finding_id),
            )
            db.execute(
                "INSERT INTO review_history(finding_id, from_status, to_status, reviewer, comment, changed_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (finding_id, current.value, status.value, reviewer, comment, now),
            )
            try:
                self._insert_event(db, finding_id, "status_changed", current, status,
                                   reviewer, comment, reason, action_id)
            except sqlite3.IntegrityError as exc:
                raise ReviewStateError("Duplicate review action was rejected.") from exc
        return self.get(finding_id)

    def add_comment(
        self,
        finding_id: str,
        comment: str,
        *,
        reviewer: str | None = None,
        action_id: str | None = None,
    ) -> ReviewRecord:
        """Append a reviewer comment without changing status."""
        if not comment.strip():
            raise ValueError("A non-empty reviewer comment is required.")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM reviews WHERE finding_id=?", (finding_id,)).fetchone()
            if row is None:
                raise ReviewStateError("Review item was not found.")
            status = ReviewStatus(row["status"])
            try:
                self._insert_event(db, finding_id, "comment_added", status, status,
                                   reviewer, comment, None, action_id)
            except sqlite3.IntegrityError as exc:
                raise ReviewStateError("Duplicate review action was rejected.") from exc
            db.execute("UPDATE reviews SET reviewer=?, comment=?, updated_at=? WHERE finding_id=?",
                       (reviewer, comment, now, finding_id))
        return self.get(finding_id)

    def history(self, finding_id: str) -> tuple[ReviewTransition, ...]:
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM reviews WHERE finding_id=?", (finding_id,)).fetchone()
            if exists is None:
                raise ReviewStateError("Review item was not found.")
            rows = db.execute(
                "SELECT * FROM review_history WHERE finding_id=? ORDER BY history_id",
                (finding_id,),
            ).fetchall()
        return tuple(ReviewTransition(
            finding_id=row["finding_id"],
            from_status=ReviewStatus(row["from_status"]),
            to_status=ReviewStatus(row["to_status"]),
            reviewer=row["reviewer"],
            comment=row["comment"],
            changed_at=row["changed_at"],
        ) for row in rows)

    def events(self, finding_id: str) -> tuple[ReviewEvent, ...]:
        """Return all append-only audit events in creation order."""
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM reviews WHERE finding_id=?", (finding_id,)).fetchone()
            if exists is None:
                raise ReviewStateError("Review item was not found.")
            rows = db.execute(
                "SELECT * FROM review_events WHERE finding_id=? ORDER BY event_id", (finding_id,)
            ).fetchall()
        return tuple(ReviewEvent(
            event_id=row["event_id"], finding_id=row["finding_id"], action_id=row["action_id"],
            event_type=row["event_type"],
            from_status=ReviewStatus(row["from_status"]) if row["from_status"] else None,
            to_status=ReviewStatus(row["to_status"]) if row["to_status"] else None,
            reviewer=row["reviewer"], comment=row["comment"], reason=row["reason"],
            created_at=row["created_at"],
        ) for row in rows)
