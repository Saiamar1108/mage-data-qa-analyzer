"""Scheduled runs and daily backups.

A schedule is one of:

* ``rerun`` (regression): the approved test cases of a reviewed run are copied into a new run and executed
  against the application as it is now. Nothing is generated or approved automatically: the cases are the ones
  a person approved. The outcome lists tests that passed last time and fail now.
* ``full``: explore, generate, then stop for review, like a run started by hand. With ``auto_approve`` the
  automated cases are approved by the schedule and executed; the run says so ("approved by schedule").

Before each run the schedule signs in with its saved credential (if it has one), so a session that expired
overnight does not turn every test into "signed out".

When: ``{"every": "day" | "weekday" | "week" | "hours", "time": "HH:MM", "weekday": 0-6 (Mon=0), "hours": N}``
in the server's local time. A schedule that was due while the server was down runs once when it comes back
(never once per missed slot).

The scheduler thread runs inside the API process (set ``AUTOTEST_SCHEDULER=0`` to switch it off). Firing is
claimed with a conditional UPDATE, so two processes never start the same slot twice.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import backup, migrations
from .models import ReviewStatus, RunStage

log = logging.getLogger("autotest.scheduler")
KINDS = ("rerun", "full")
EVERY = ("day", "weekday", "week", "hours")
PENDING_TIMEOUT_S = 8 * 3600
SIGN_IN_TIMEOUT_S = 300


def _now() -> datetime:
    return datetime.now().astimezone()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _parse(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


# ---- cadence ------------------------------------------------------------------------
def validate_cadence(c: dict) -> dict:
    every = c.get("every")
    if every not in EVERY:
        raise ValueError(f"every must be one of {', '.join(EVERY)}.")
    out: dict[str, Any] = {"every": every}
    if every == "hours":
        hours = int(c.get("hours") or 0)
        if not 1 <= hours <= 168:
            raise ValueError("hours must be between 1 and 168.")
        out["hours"] = hours
        return out
    t = str(c.get("time") or "")
    try:
        hh, mm = (int(x) for x in t.split(":"))
        assert 0 <= hh < 24 and 0 <= mm < 60
    except (ValueError, AssertionError):
        raise ValueError("time must be HH:MM (24-hour).") from None
    out["time"] = f"{hh:02d}:{mm:02d}"
    if every == "week":
        day = int(c.get("weekday", -1))
        if not 0 <= day <= 6:
            raise ValueError("weekday must be 0 (Monday) to 6 (Sunday).")
        out["weekday"] = day
    return out


def next_after(c: dict, after: datetime) -> datetime:
    """The first slot strictly after `after`."""
    if c["every"] == "hours":
        return after + timedelta(hours=c["hours"])
    hh, mm = (int(x) for x in c["time"].split(":"))
    slot = after.replace(hour=hh, minute=mm, second=0, microsecond=0)
    for _ in range(9):
        if slot > after and (c["every"] == "day"
                             or (c["every"] == "weekday" and slot.weekday() < 5)
                             or (c["every"] == "week" and slot.weekday() == c["weekday"])):
            return slot
        slot += timedelta(days=1)
    return slot


def describe(c: dict) -> str:
    if c["every"] == "hours":
        return f"every {c['hours']} hour(s)"
    days = {"day": "every day", "weekday": "Monday to Friday"}.get(c["every"]) or \
        "every " + ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][c["weekday"]]
    return f"{days} at {c['time']}"


# ---- storage -------------------------------------------------------------------------
class ScheduleStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        migrations.migrate(path)

    def _db(self) -> sqlite3.Connection:
        return migrations.connect(self.path)

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        for key in ("cadence", "config", "last_outcome", "pending"):
            d[key] = json.loads(d[key]) if d.get(key) else None
        d["when"] = describe(d["cadence"])
        return d

    def list(self) -> list[dict]:
        db = self._db()
        try:
            return [self._row(r) for r in db.execute("SELECT * FROM schedules ORDER BY id")]
        finally:
            db.close()

    def get(self, sid: int) -> dict | None:
        db = self._db()
        try:
            r = db.execute("SELECT * FROM schedules WHERE id=?", (sid,)).fetchone()
            return self._row(r) if r else None
        finally:
            db.close()

    def create(self, name: str, kind: str, cadence: dict, config: dict, enabled: bool = True) -> dict:
        now = _now()
        db = self._db()
        try:
            cur = db.execute("INSERT INTO schedules (name, kind, enabled, cadence, config, next_run_at, created_at,"
                             " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (name, kind, int(enabled), json.dumps(cadence), json.dumps(config),
                              _iso(next_after(cadence, now)), _iso(now), _iso(now)))
            sid = int(cur.lastrowid)
        finally:
            db.close()
        return self.get(sid)

    def update(self, sid: int, **fields) -> dict | None:
        if not fields:
            return self.get(sid)
        sets, values = [], []
        for key, value in fields.items():
            sets.append(f"{key}=?")
            values.append(json.dumps(value) if key in ("cadence", "config", "last_outcome", "pending")
                          and value is not None else (int(value) if key == "enabled" else value))
        sets.append("updated_at=?")
        values += [_iso(_now()), sid]
        db = self._db()
        try:
            db.execute(f"UPDATE schedules SET {', '.join(sets)} WHERE id=?", values)
        finally:
            db.close()
        return self.get(sid)

    def delete(self, sid: int) -> bool:
        db = self._db()
        try:
            return db.execute("DELETE FROM schedules WHERE id=?", (sid,)).rowcount > 0
        finally:
            db.close()

    def claim(self, sid: int, expected_next: str | None, new_next: str) -> bool:
        """Move a due schedule to its next slot; only the process whose UPDATE wins fires it."""
        db = self._db()
        try:
            return db.execute("UPDATE schedules SET next_run_at=?, last_run_at=?, updated_at=? WHERE id=? AND "
                              "next_run_at IS ?", (new_next, _iso(_now()), _iso(_now()), sid, expected_next)
                              ).rowcount == 1
        finally:
            db.close()

    # small key/value state shared with app/monitor.py (last backup attempt, last alerts sent ...)
    def state(self, key: str) -> Any:
        db = self._db()
        try:
            r = db.execute("SELECT value FROM monitor_state WHERE key=?", (key,)).fetchone()
            return json.loads(r["value"]) if r else None
        finally:
            db.close()

    def set_state(self, key: str, value: Any) -> None:
        db = self._db()
        try:
            db.execute("INSERT INTO monitor_state (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) "
                       "DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                       (key, json.dumps(value), _iso(_now())))
        finally:
            db.close()


# ---- the scheduler thread ----------------------------------------------------------------------
class Scheduler:
    def __init__(self, pipeline, schedules: ScheduleStore, data_dir: Path, poll_s: float = 30.0,
                 alerts=None) -> None:
        self.alerts = alerts  # () -> list of current alerts (app/monitor.py), posted to the webhook if set
        self._last_alert_check = 0.0
        self.pipeline = pipeline
        self.schedules = schedules
        self.data_dir = data_dir
        self.poll_s = poll_s
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.firing: set[int] = set()
        self._lock = threading.Lock()

    def start(self) -> "Scheduler":
        self.thread = threading.Thread(target=self._loop, name="autotest-scheduler", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the loop must survive anything one tick does
                log.exception("scheduler tick failed")
            self.schedules.set_state("scheduler_heartbeat", _iso(_now()))
            if self.alerts and time.monotonic() - self._last_alert_check > 300:
                self._last_alert_check = time.monotonic()
                try:
                    from .monitor import notify
                    notify(self.alerts(), self.schedules)
                except Exception:  # noqa: BLE001
                    log.exception("alert check failed")
            self._stop.wait(self.poll_s)

    def tick(self, now: datetime | None = None) -> list[int]:
        """Back up if due, follow up started runs, start due schedules. Returns the ids started."""
        now = now or _now()
        self._backup_if_due(now)
        started = []
        for sch in self.schedules.list():
            if sch["pending"]:
                self._follow_up(sch, now)
                continue
            due = _parse(sch["next_run_at"])
            if not sch["enabled"] or not due or due > now or sch["id"] in self.firing:
                continue
            if self.schedules.claim(sch["id"], sch["next_run_at"], _iso(next_after(sch["cadence"], now))):
                started.append(sch["id"])
                with self._lock:
                    self.firing.add(sch["id"])
                threading.Thread(target=self._fire, args=(sch,), name=f"schedule-{sch['id']}", daemon=True).start()
        return started

    def run_now(self, sid: int) -> None:
        sch = self.schedules.get(sid)
        if not sch:
            raise KeyError(sid)
        if sch["pending"] or sid in self.firing:
            raise RuntimeError("This schedule's previous run has not finished yet.")
        with self._lock:
            self.firing.add(sid)
        threading.Thread(target=self._fire, args=(sch,), name=f"schedule-{sid}", daemon=True).start()

    # ---- one firing ----
    def _fire(self, sch: dict) -> None:
        try:
            session_id = self._sign_in(sch["config"].get("credential_id"))
            if sch["kind"] == "rerun":
                run_id = self.pipeline.rerun(int(sch["config"]["run_id"]), session_id=session_id,
                                             note=f"schedule '{sch['name']}'")
                self.pipeline.execute(run_id)
                step = "execute"
            else:
                c = sch["config"]
                run_id = self.pipeline.start(c["url"], bool(c.get("authorized", True)), c.get("ai_mode", "rule"),
                                             c.get("max_screens"), session_id=session_id,
                                             seed_paths=c.get("seed_paths") or [], coverage=c.get("coverage", "full"),
                                             write_mode=c.get("write_mode") or "read_only",
                                             test_env_confirmed=bool(c.get("test_env_confirmed")))
                step = "explore"
            self.schedules.update(sch["id"], last_run_id=run_id, last_run_at=_iso(_now()),
                                  pending={"run_id": run_id, "step": step, "since": _iso(_now())})
            log.info("schedule %s started run %s (%s)", sch["id"], run_id, step)
        except Exception as exc:  # noqa: BLE001 - recorded as the schedule's outcome
            log.warning("schedule %s could not start: %s", sch["id"], exc)
            self.schedules.update(sch["id"], last_run_at=_iso(_now()), pending=None,
                                  last_outcome={"status": "error", "at": _iso(_now()),
                                                "message": f"Not started: {str(exc)[:300]}"})
        finally:
            with self._lock:
                self.firing.discard(sch["id"])

    def _sign_in(self, credential_id: str | None) -> str | None:
        if not credential_id:
            return None
        sessions = self.pipeline.sessions
        meta = sessions.start_auto(credential_id, name="scheduled sign-in")
        deadline = time.monotonic() + SIGN_IN_TIMEOUT_S
        while time.monotonic() < deadline:
            now = sessions.get(meta["id"]) or {}
            if now.get("status") == "saved":
                return meta["id"]
            if now.get("status") in ("failed", "cancelled"):
                raise RuntimeError(f"Sign-in with the saved credential failed: {now.get('error') or 'unknown'}")
            self._stop.wait(2)
        raise RuntimeError("Sign-in with the saved credential did not finish in time.")

    def _follow_up(self, sch: dict, now: datetime) -> None:
        pend = sch["pending"]
        run = self.pipeline.store.get_run(int(pend["run_id"]))
        since = _parse(pend.get("since")) or now
        if not run:
            self.schedules.update(sch["id"], pending=None,
                                  last_outcome={"status": "error", "at": _iso(now), "message": "Run disappeared"})
            return
        stage = run["stage"]
        if stage == RunStage.FAILED.value:
            self.schedules.update(sch["id"], pending=None, last_outcome={
                "status": "error", "at": _iso(now), "run_id": run["id"],
                "message": (run.get("error") or run.get("message") or "Run failed")[:300]})
            return
        if pend["step"] == "explore" and stage == RunStage.AWAITING_REVIEW.value:
            cases = self.pipeline.store.get_test_cases(run["id"])
            automated = [c for c in cases if c.automation != "manual"]
            if not sch["config"].get("auto_approve"):
                self.schedules.update(sch["id"], pending=None, last_outcome={
                    "status": "review", "at": _iso(now), "run_id": run["id"],
                    "message": f"{len(cases)} test cases generated; waiting for review."})
                return
            for c in automated:
                c.status = ReviewStatus.APPROVED
            self.pipeline.store.upsert_test_cases(run["id"], automated)
            self.pipeline.store.merge_options(run["id"], {"approved_by_schedule": sch["name"]})
            try:
                self.pipeline.execute(run["id"])
            except Exception as exc:  # noqa: BLE001
                self.schedules.update(sch["id"], pending=None, last_outcome={
                    "status": "error", "at": _iso(now), "run_id": run["id"], "message": str(exc)[:300]})
                return
            self.schedules.update(sch["id"], pending={**pend, "step": "execute", "since": _iso(now),
                                                      "auto_approved": len(automated)})
            return
        if pend["step"] == "execute" and stage == RunStage.COMPLETED.value:
            self.schedules.update(sch["id"], pending=None, last_outcome=self._outcome(sch, run, now, pend))
            return
        if (now - since).total_seconds() > PENDING_TIMEOUT_S:
            self.schedules.update(sch["id"], pending=None, last_outcome={
                "status": "error", "at": _iso(now), "run_id": run["id"],
                "message": f"Still '{stage}' after {PENDING_TIMEOUT_S // 3600} h; no longer followed."})

    def _outcome(self, sch: dict, run: dict, now: datetime, pend: dict) -> dict:
        summary = run.get("summary") or {}
        store = self.pipeline.store
        now_res = {r.test_case_id: r.outcome for r in store.get_results(run["id"])}
        prev_id = (sch.get("last_outcome") or {}).get("run_id") or \
            (sch["config"].get("run_id") if sch["kind"] == "rerun" else None)
        prev_res = {r.test_case_id: r.outcome for r in store.get_results(int(prev_id))} if prev_id else {}
        new_failures = sorted(cid for cid, o in now_res.items() if o in ("failed", "error")
                              and prev_res.get(cid) == "passed")
        fixed = sorted(cid for cid, o in now_res.items() if o == "passed" and prev_res.get(cid) in ("failed", "error"))
        bad = (summary.get("failed") or 0) + (summary.get("error") or 0)
        return {"status": "failed" if bad else "passed", "at": _iso(now), "run_id": run["id"],
                "compared_with": prev_id, "total": summary.get("total"), "passed": summary.get("passed"),
                "failed": bad, "blocked": summary.get("blocked"), "new_failures": new_failures[:50],
                "fixed": fixed[:50], "auto_approved": pend.get("auto_approved"),
                "message": f"{summary.get('passed')} passed, {bad} failed, {summary.get('blocked')} blocked"
                           + (f"; {len(new_failures)} newly failing" if new_failures else "")}

    # ---- backups ----
    def _backup_if_due(self, now: datetime) -> None:
        if os.environ.get("AUTOTEST_BACKUPS", "1") == "0":
            return
        at = os.environ.get("AUTOTEST_BACKUP_TIME", "02:30")
        cadence = validate_cadence({"every": "day", "time": at})
        last = self.schedules.state("backup_last_attempt")
        last_dt = _parse(last) if last else None
        # due: the daily slot since the last attempt has passed, or no attempt yet and no good backup in 26 h
        due = (last_dt is not None and next_after(cadence, last_dt) <= now)
        if last_dt is None:
            good = backup.latest_good(self.data_dir)
            due = not good or (now - _parse(good["created_at"])).total_seconds() > 26 * 3600
        if not due:
            return
        self.schedules.set_state("backup_last_attempt", _iso(now))
        try:
            man = backup.create(self.data_dir, reason="daily")
            self.schedules.set_state("backup_last_result", {"ok": man["ok"], "name": man["name"], "at": _iso(now)})
            log.info("backup %s written (%s)", man["name"], "ok" if man["ok"] else man["integrity"])
        except Exception as exc:  # noqa: BLE001
            self.schedules.set_state("backup_last_result", {"ok": False, "error": str(exc)[:300], "at": _iso(now)})
            log.exception("backup failed")
