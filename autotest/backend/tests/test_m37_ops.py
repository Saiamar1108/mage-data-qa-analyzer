"""Scheduled runs, backups and monitoring."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta

import pytest

from app import backup, monitor, scheduler
from app.db import Store
from app.models import ReviewStatus, RunStage, TestCase, TestResult
from app.scheduler import Scheduler, ScheduleStore, describe, next_after, validate_cadence


def _case(n: int, approved: bool = True) -> TestCase:
    return TestCase(id=f"TC-{n:03d}", screen_id="S1", title=f"case {n}", category="functional", steps=[],
                    expected_result="-", status=ReviewStatus.APPROVED if approved else ReviewStatus.PENDING)


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone()


# ---- cadence ----------------------------------------------------------------------------------
def test_cadences_are_validated():
    assert validate_cadence({"every": "day", "time": "2:5"}) == {"every": "day", "time": "02:05"}
    assert validate_cadence({"every": "week", "time": "09:00", "weekday": 4})["weekday"] == 4
    for bad in ({"every": "month"}, {"every": "day", "time": "25:00"}, {"every": "day"},
                {"every": "week", "time": "09:00"}, {"every": "hours", "hours": 0}, {"every": "hours", "hours": 200}):
        with pytest.raises(ValueError):
            validate_cadence(bad)


def test_next_slot_for_each_cadence():
    wed_10 = _at("2026-12-09T10:00:00")  # a Wednesday
    assert next_after({"every": "day", "time": "02:30"}, wed_10) == _at("2026-12-10T02:30:00")
    assert next_after({"every": "day", "time": "11:00"}, wed_10) == _at("2026-12-09T11:00:00")
    fri_23 = _at("2026-12-11T23:00:00")
    assert next_after({"every": "weekday", "time": "06:00"}, fri_23) == _at("2026-12-14T06:00:00")  # Monday
    assert next_after({"every": "week", "time": "06:00", "weekday": 0}, wed_10) == _at("2026-12-14T06:00:00")
    assert next_after({"every": "hours", "hours": 6}, wed_10) == _at("2026-12-09T16:00:00")
    assert describe({"every": "weekday", "time": "06:00"}) == "Monday to Friday at 06:00"


# ---- schedule store ---------------------------------------------------------------------------
def test_a_due_slot_is_claimed_by_one_caller_only(tmp_path):
    db = tmp_path / "autotest.sqlite3"
    Store(db)
    s = ScheduleStore(db)
    sch = s.create("nightly", "rerun", {"every": "day", "time": "02:00"}, {"run_id": 1})
    first = s.claim(sch["id"], sch["next_run_at"], "2030-01-01T00:00:00+00:00")
    second = s.claim(sch["id"], sch["next_run_at"], "2030-01-01T00:00:00+00:00")
    assert first and not second
    s.set_state("k", {"a": 1})
    assert s.state("k") == {"a": 1} and s.state("missing") is None
    assert s.delete(sch["id"]) and s.get(sch["id"]) is None


# ---- the scheduler with a stand-in pipeline -------------------------------------------------------
class FakeSessions:
    def __init__(self, ok=True):
        self.ok = ok
        self.started = []

    def start_auto(self, credential_id, name=None):
        self.started.append(credential_id)
        return {"id": "sess1"}

    def get(self, sid):
        return {"status": "saved"} if self.ok else {"status": "failed", "error": "wrong password"}


class FakePipeline:
    """Runs synchronously: rerun copies cases, execute records the results given in `outcomes`."""

    def __init__(self, store: Store, outcomes: dict[str, str]):
        self.store, self.outcomes, self.sessions = store, outcomes, FakeSessions()
        self.started_full = []

    def rerun(self, base_run_id, session_id=None, note=""):
        base = self.store.get_run(base_run_id)
        rid = self.store.create_run(base["url"], "rule", 5, session_id, {"rerun_of": base_run_id})
        self.store.save_test_cases(rid, [c for c in self.store.get_test_cases(base_run_id)
                                         if c.status == ReviewStatus.APPROVED])
        self.store.set_stage(rid, RunStage.AWAITING_REVIEW)
        return rid

    def execute(self, run_id):
        results = [TestResult(test_case_id=c.id, outcome=self.outcomes.get(c.id, "passed"))
                   for c in self.store.get_test_cases(run_id) if c.status == ReviewStatus.APPROVED]
        self.store.save_results(run_id, results)
        failed = sum(r.outcome == "failed" for r in results)
        self.store.set_summary(run_id, {"total": len(results), "passed": len(results) - failed, "failed": failed,
                                        "error": 0, "blocked": 0})
        self.store.set_stage(run_id, RunStage.COMPLETED)

    def start(self, url, authorized, ai_mode, max_screens, **kw):
        rid = self.store.create_run(url, ai_mode, 5, kw.get("session_id"), {})
        self.store.save_test_cases(rid, [_case(1, approved=False), _case(2, approved=False)])
        self.store.set_stage(rid, RunStage.AWAITING_REVIEW)
        self.started_full.append(kw)
        return rid


def _wait_fired(sch: Scheduler):
    for t in [t for t in threading.enumerate() if t.name.startswith("schedule-")]:
        t.join(timeout=10)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOTEST_BACKUPS", "0")
    db = tmp_path / "autotest.sqlite3"
    store = Store(db)
    base = store.create_run("https://app.example.test/", "rule", 5, None, {})
    store.save_test_cases(base, [_case(1), _case(2), _case(3, approved=False)])
    store.save_results(base, [TestResult(test_case_id="TC-001", outcome="passed"),
                              TestResult(test_case_id="TC-002", outcome="failed")])
    store.set_stage(base, RunStage.COMPLETED)
    schedules = ScheduleStore(db)
    return store, schedules, base, tmp_path


def test_a_due_rerun_runs_the_approved_cases_and_reports_what_changed(world):
    store, schedules, base, data = world
    pipe = FakePipeline(store, {"TC-001": "failed", "TC-002": "passed"})
    sch = schedules.create("nightly", "rerun", {"every": "day", "time": "02:00"},
                           {"run_id": base, "credential_id": "cred1"})
    s = Scheduler(pipe, schedules, data)
    later = datetime.now().astimezone() + timedelta(days=2)
    assert s.tick(later) == [sch["id"]]
    _wait_fired(s)
    assert s.tick(later) == []  # the slot moved on: not fired twice
    out = schedules.get(sch["id"])["last_outcome"]
    assert out["status"] == "failed" and out["compared_with"] == base
    assert out["new_failures"] == ["TC-001"] and out["fixed"] == ["TC-002"]
    assert out["total"] == 2  # only the approved cases ran
    assert pipe.sessions.started == ["cred1"]  # signed in with the saved login first
    assert schedules.get(sch["id"])["next_run_at"] > later.isoformat()


def test_a_disabled_or_future_schedule_does_not_fire(world):
    store, schedules, base, data = world
    s = Scheduler(FakePipeline(store, {}), schedules, data)
    schedules.create("off", "rerun", {"every": "hours", "hours": 1}, {"run_id": base}, enabled=False)
    schedules.create("later", "rerun", {"every": "hours", "hours": 1}, {"run_id": base})
    assert s.tick() == []


def test_a_failed_sign_in_is_the_outcome_not_a_run(world):
    store, schedules, base, data = world
    pipe = FakePipeline(store, {})
    pipe.sessions.ok = False
    sch = schedules.create("nightly", "rerun", {"every": "hours", "hours": 1}, {"run_id": base, "credential_id": "c"})
    s = Scheduler(pipe, schedules, data)
    s.tick(datetime.now().astimezone() + timedelta(hours=2))
    _wait_fired(s)
    after = schedules.get(sch["id"])
    assert after["last_outcome"]["status"] == "error" and "wrong password" in after["last_outcome"]["message"]
    assert after["pending"] is None and len(store.list_runs()) == 1


def test_a_full_run_waits_for_review_unless_auto_approve(world):
    store, schedules, _base, data = world
    pipe = FakePipeline(store, {})
    s = Scheduler(pipe, schedules, data)
    later = datetime.now().astimezone() + timedelta(days=8)
    review = schedules.create("explore", "full", {"every": "day", "time": "01:00"}, {"url": "https://app.example.test/"})
    auto = schedules.create("explore-auto", "full", {"every": "day", "time": "01:00"},
                            {"url": "https://app.example.test/", "auto_approve": True})
    s.tick(later)
    _wait_fired(s)
    s.tick(later)  # follow-up: review needed / approved and executed
    s.tick(later)  # follow-up: completed
    r = schedules.get(review["id"])["last_outcome"]
    a = schedules.get(auto["id"])["last_outcome"]
    assert r["status"] == "review" and not store.get_results(r["run_id"])
    assert a["status"] == "passed" and a["auto_approved"] == 2
    assert store.get_run(a["run_id"])["options"]["approved_by_schedule"] == "explore-auto"


def test_run_now_refuses_while_the_previous_run_is_pending(world):
    store, schedules, base, data = world
    s = Scheduler(FakePipeline(store, {}), schedules, data)
    sch = schedules.create("n", "rerun", {"every": "hours", "hours": 1}, {"run_id": base})
    schedules.update(sch["id"], pending={"run_id": base, "step": "execute", "since": "2026-01-01T00:00:00+00:00"})
    with pytest.raises(RuntimeError):
        s.run_now(sch["id"])


# ---- backups -----------------------------------------------------------------------------------
@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOTEST_BACKUP_DIR", raising=False)
    store = Store(tmp_path / "autotest.sqlite3")
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / ".key").write_bytes(b"secret-key")
    store.create_run("https://a.example.test/", "rule", 5, None, {})
    return tmp_path, store


def test_backup_is_consistent_checked_and_rotated(data, monkeypatch):
    path, _store = data
    monkeypatch.setenv("AUTOTEST_BACKUP_KEEP", "2")
    first = backup.create(path)
    assert first["ok"] and first["runs"] == 1 and first["includes_key"]
    folder = path / "backups" / first["name"]
    assert (folder / "session.key").read_bytes() == b"secret-key"
    assert oct((folder / "autotest.sqlite3").stat().st_mode)[-3:] == "600"
    backup.create(path)
    backup.create(path)
    names = [b["name"] for b in backup.list_backups(path)]
    assert len(names) == 2 and first["name"] not in names  # the oldest was removed


def test_a_backup_without_the_key_when_asked(data, monkeypatch):
    path, _store = data
    monkeypatch.setenv("AUTOTEST_BACKUP_INCLUDE_KEY", "0")
    man = backup.create(path)
    assert not man["includes_key"] and not (path / "backups" / man["name"] / "session.key").exists()


def test_restore_brings_back_the_data_and_keeps_what_it_replaced(data):
    path, store = data
    man = backup.create(path)
    store.create_run("https://b.example.test/", "rule", 5, None, {})
    (path / "sessions" / ".key").write_bytes(b"new-key")
    out = backup.restore(path, path / "backups" / man["name"])
    assert len(Store(path / "autotest.sqlite3").list_runs()) == 1
    assert (path / "sessions" / ".key").read_bytes() == b"secret-key"
    saved = sqlite3.connect(f"{out['previous_saved_in']}/autotest.sqlite3")
    assert saved.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2  # the replaced data is kept


def test_a_damaged_backup_is_not_restored(data):
    path, _store = data
    man = backup.create(path)
    folder = path / "backups" / man["name"]
    meta = json.loads((folder / "manifest.json").read_text())
    (folder / "manifest.json").write_text(json.dumps({**meta, "ok": False, "integrity": "bad page"}))
    with pytest.raises(ValueError):
        backup.restore(path, folder)
    assert backup.latest_good(path) is None


def test_the_daily_backup_runs_once_per_slot(data, monkeypatch):
    path, _store = data
    monkeypatch.setenv("AUTOTEST_BACKUPS", "1")
    schedules = ScheduleStore(path / "autotest.sqlite3")
    s = Scheduler(None, schedules, path)
    now = datetime.now().astimezone()
    s._backup_if_due(now)  # no backup yet: made now
    s._backup_if_due(now + timedelta(minutes=5))
    assert len(backup.list_backups(path)) == 1
    s._backup_if_due(now + timedelta(days=1, hours=1))  # the next daily slot has passed
    assert len(backup.list_backups(path)) == 2
    assert schedules.state("backup_last_result")["ok"]


# ---- monitoring --------------------------------------------------------------------------------
class Queue:
    def __init__(self, running=0, oldest=None):
        self.running, self.oldest = running, oldest

    def stats(self):
        return {"queued": 1 if self.oldest else 0, "running": self.running, "max_running": 1, "max_queued": 10}

    def oldest_queued_age_s(self):
        return self.oldest


def _status(path, store, schedules, **kw):
    args = dict(store=store, schedules=schedules, queue=Queue(), data_dir=path, db_path=path / "autotest.sqlite3",
                gemini_configured=True, scheduler_on=False, check_targets=True)
    args.update(kw)
    return monitor.status(**args)


def test_monitoring_reports_missing_backups_a_stalled_scheduler_and_a_stuck_queue(data, monkeypatch):
    monkeypatch.setenv("AUTOTEST_BACKUPS", "1")
    path, store = data
    schedules = ScheduleStore(path / "autotest.sqlite3")
    st = _status(path, store, schedules, scheduler_on=True, queue=Queue(oldest=3600), gemini_configured=False)
    keys = {a["key"]: a["level"] for a in st["alerts"]}
    assert keys["backup_stale"] == "warning" and keys["scheduler"] == "critical"
    assert keys["queue_stuck"] == "critical" and keys["gemini"] == "info"
    assert not st["ok"] and st["database"]["ok"] and st["recent_runs"][0]["url"] == "https://a.example.test/"
    backup.create(path)
    schedules.set_state("scheduler_heartbeat", datetime.now().astimezone().isoformat(timespec="seconds"))
    st = _status(path, store, schedules, scheduler_on=True)
    assert st["ok"] and not [a for a in st["alerts"] if a["level"] != "info"], st["alerts"]


def test_monitoring_reports_regressions_errors_and_an_unreachable_target(data):
    path, store = data
    schedules = ScheduleStore(path / "autotest.sqlite3")
    backup.create(path)
    import socket
    with socket.socket() as sock:  # a port nothing listens on
        sock.bind(("127.0.0.1", 0))
        dead = sock.getsockname()[1]
    a = schedules.create("a", "full", {"every": "day", "time": "01:00"}, {"url": f"http://127.0.0.1:{dead}/"})
    b = schedules.create("b", "full", {"every": "day", "time": "01:00"}, {"url": f"http://127.0.0.1:{dead}/x"})
    schedules.update(a["id"], last_outcome={"status": "failed", "run_id": 9, "new_failures": ["TC-004"]})
    schedules.update(b["id"], last_outcome={"status": "error", "message": "Not started: sign-in failed"})
    st = _status(path, store, schedules)
    keys = {x["key"]: x for x in st["alerts"]}
    assert "TC-004" in keys[f"schedule_{a['id']}_regress_9"]["message"]
    assert keys[f"schedule_{b['id']}_error"]["level"] == "critical"
    assert keys[f"target_http://127.0.0.1:{dead}"]["level"] == "critical"
    assert st["targets"][0]["schedules"] == ["a", "b"]


def test_alerts_are_posted_once_and_only_to_an_https_webhook(data, monkeypatch):
    path, _store = data
    schedules = ScheduleStore(path / "autotest.sqlite3")
    posted = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=10):
        posted.append(json.loads(req.data))
        return Resp()

    monkeypatch.setattr(monitor.urllib.request, "urlopen", fake_urlopen)
    alerts = [{"level": "critical", "key": "disk", "message": "1 GB free"},
              {"level": "info", "key": "gemini", "message": "not configured"}]
    monkeypatch.setenv("AUTOTEST_ALERT_WEBHOOK", "http://hooks.example.test/x")
    assert monitor.notify(alerts, schedules) == [] and not posted  # plain http is never used
    schedules.set_state("alerts_sent", [])
    monkeypatch.setenv("AUTOTEST_ALERT_WEBHOOK", "https://hooks.example.test/x")
    assert monitor.notify(alerts, schedules) == ["disk"]
    assert monitor.notify(alerts, schedules) == []  # not repeated
    assert posted == [{"text": "AutoTest critical: 1 GB free"}]
    monitor.notify([], schedules)  # cleared ...
    assert monitor.notify(alerts, schedules) == ["disk"]  # ... and back: sent again


# ---- API ---------------------------------------------------------------------------------------
def test_schedule_backup_and_monitor_endpoints(api):
    client, main = api
    run_id = main.store.create_run("https://app.example.test/", "rule", 5, None, {})
    main.store.save_test_cases(run_id, [_case(1), _case(2, approved=False)])
    main.store.set_stage(run_id, RunStage.COMPLETED)
    bad = client.post("/api/schedules", json={"name": "x", "kind": "rerun", "cadence": {"every": "day", "time": "02:00"},
                                              "run_id": 99999})
    assert bad.status_code == 400
    bad = client.post("/api/schedules", json={"name": "x", "kind": "full", "cadence": {"every": "day", "time": "02:00"},
                                              "url": "https://app.example.test/"})
    assert bad.status_code == 400  # no authorization confirmation
    r = client.post("/api/schedules", json={"name": "nightly", "kind": "rerun", "run_id": run_id,
                                            "cadence": {"every": "weekday", "time": "06:30"}})
    assert r.status_code == 201 and r.json()["when"] == "Monday to Friday at 06:30"
    sid = r.json()["id"]
    assert [s["name"] for s in client.get("/api/schedules").json()] == ["nightly"]
    r = client.put(f"/api/schedules/{sid}", json={"name": "nightly", "kind": "rerun", "run_id": run_id,
                                                  "enabled": False, "cadence": {"every": "hours", "hours": 4}})
    assert r.status_code == 200 and not r.json()["enabled"]
    b = client.post("/api/backups")
    assert b.status_code == 201 and b.json()["ok"]
    assert client.get("/api/backups").json()[0]["name"] == b.json()["name"]
    m = client.get("/api/monitor").json()
    assert m["backups"]["latest_good"]["name"] == b.json()["name"] and m["schedules"][0]["name"] == "nightly"
    actions = [e["action"] for e in client.get("/api/audit").json()]
    assert {"schedule_create", "schedule_update", "backup_create"} <= set(actions)
    assert client.delete(f"/api/schedules/{sid}").status_code == 200
    assert client.get("/api/schedules").json() == []


def test_rerun_copies_only_the_approved_automated_cases(api):
    _client, main = api
    run_id = main.store.create_run("https://app.example.test/", "rule", 5, None, {"coverage": "full"})
    manual = _case(3).model_copy(update={"automation": "manual"})
    main.store.save_test_cases(run_id, [_case(1), _case(2, approved=False), manual])
    main.store.set_summary(run_id, {"infrastructure": {"app_entry": {"entry": "https://app.example.test/"}}})
    main.store.set_stage(run_id, RunStage.COMPLETED)
    new = main.pipeline.rerun(run_id, note="test")
    run = main.store.get_run(new)
    assert [c.id for c in main.store.get_test_cases(new)] == ["TC-001"]
    assert run["stage"] == "awaiting_review" and run["options"]["rerun_of"] == run_id
    assert run["options"]["coverage"] == "full"
    assert run["summary"]["infrastructure"]["app_entry"]["entry"] == "https://app.example.test/"
    with pytest.raises(ValueError):
        main.pipeline.rerun(new + 100)
