"""Phase 4: error format, request ids, audit log, health/readiness, log redaction, artifact paths, migrations.

There is no authentication by decision (see docs/ENGINEERING_PLAN.md, Phase 4); nothing here tests access
control.
"""

import json
import logging
import sqlite3

import pytest

from app import migrations
from app.logs import JsonFormatter, redact


@pytest.fixture()
def client(api):
    return api[0]


@pytest.fixture()
def main(api):
    return api[1]


def _run_with_report(main, text="report"):
    rid = main.store.create_run("http://127.0.0.1:9/", "heuristic", 5)
    d = main.RUNS_DIR / str(rid)
    d.mkdir(parents=True)
    (d / "report.html").write_text(f"{text} {rid}")
    return rid


# ---- errors ------------------------------------------------------------------------------
def test_errors_have_one_shape_with_a_request_id(client):
    r = client.get("/api/runs/999999")
    err = r.json()["error"]
    assert r.status_code == 404 and err["code"] == "not_found" and err["message"] == "Run not found"
    assert err["request_id"] == r.headers["x-request-id"]
    v = client.post("/api/runs", json={"url": "short", "max_screens": 0})
    assert v.status_code == 422 and v.json()["error"]["code"] == "validation_failed"
    assert {f["field"] for f in v.json()["error"]["details"]["fields"]} >= {"url", "max_screens"}
    bad = client.post("/api/runs", json={"url": "https://prod.example.com", "authorized": True})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_request"


def test_request_ids_are_echoed_only_when_safe(client):
    assert client.get("/api/health", headers={"X-Request-ID": "abcdef123456"}).headers["x-request-id"] == "abcdef123456"
    assert client.get("/api/health", headers={"X-Request-ID": "x\"; drop"}).headers["x-request-id"] != "x\"; drop"


def test_unexpected_errors_do_not_leak_internals(main, monkeypatch):
    from fastapi.testclient import TestClient

    def boom():
        raise RuntimeError("secret path /etc/shadow")

    monkeypatch.setattr(main.store, "list_runs", boom)
    r = TestClient(main.app, raise_server_exceptions=False, client=("127.0.0.1", 50000)).get("/api/runs")
    assert r.status_code == 500 and "shadow" not in r.text and r.json()["error"]["request_id"]


# ---- audit -------------------------------------------------------------------------------
def test_state_changes_and_refusals_are_audited(client, main):
    client.post("/api/runs", json={"url": "https://prod.example.com", "authorized": True})  # refused
    rid = _run_with_report(main)
    client.post(f"/api/runs/{rid}/test-cases/status", json={"status": "approved"})
    entries = client.get("/api/audit").json()
    got = {(e["action"], e["outcome"]) for e in entries}
    assert {("run_create", "rejected"), ("case_status", "ok")} <= got
    status = next(e for e in entries if e["action"] == "case_status")
    assert status["target"] == f"run:{rid}" and status["detail"] == {"status": "approved", "changed": 0}
    assert status["request_id"] and status["ip"]


# ---- health ------------------------------------------------------------------------------
def test_health_is_minimal_and_ready_checks_dependencies(client, main, monkeypatch):
    assert client.get("/api/health").json() == {"ok": True}
    ready = client.get("/api/ready")
    checks = ready.json()["checks"]
    assert checks["database"] and checks["migrations"] and checks["data_dir_writable"]
    monkeypatch.setattr(main.migrations, "LATEST", 99)  # schema behind the code -> not ready
    r = client.get("/api/ready")
    assert r.status_code == 503 and r.json()["checks"]["migrations"] is False


# ---- artifacts ---------------------------------------------------------------------------
def test_artifact_paths_cannot_escape_the_run_directory(client, main):
    a, b = _run_with_report(main, "first"), _run_with_report(main, "second")
    assert client.get(f"/files/runs/{b}/report.html").text == f"second {b}"
    # Plain "../" is resolved by the HTTP client before sending; encoded forms reach the server unresolved.
    for rel in (f"..%2F{a}%2Freport.html", f"%2e%2e/{a}/report.html", "%2e%2e/%2e%2e/autotest.sqlite3",
                "%2e%2e%2f%2e%2e%2fautotest.sqlite3", "%2Fetc%2Fpasswd"):
        r = client.get(f"/files/runs/{b}/{rel}")
        assert r.status_code == 404 and "first" not in r.text and "SQLite" not in r.text, rel
    assert client.get("/files/runs/999/report.html").status_code == 404


# ---- logs --------------------------------------------------------------------------------
def test_logs_are_json_and_redact_secrets():
    assert "abc123" not in redact("Authorization: Bearer abc123")
    assert "hunter2" not in redact("password=hunter2&user=a")
    assert "sid=1" not in redact("Cookie: sid=1; other=2")
    assert "AIzaSyD" not in redact("key AIzaSyD" + "x" * 30)
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "login with token=%s", ("s3cr3t",), None)
    line = json.loads(JsonFormatter().format(rec))
    assert "s3cr3t" not in line["msg"] and line["level"] == "INFO"


# ---- migrations --------------------------------------------------------------------------
def test_legacy_database_is_upgraded_once(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:  # schema of the first prototype: no version table, no session_id/options
        db.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, stage TEXT NOT NULL,"
                   " message TEXT NOT NULL DEFAULT '', error TEXT, ai_mode TEXT NOT NULL, max_screens INTEGER NOT NULL,"
                   " created_at TEXT NOT NULL, updated_at TEXT NOT NULL, summary TEXT)")
        db.execute("INSERT INTO runs (url, stage, ai_mode, max_screens, created_at, updated_at)"
                   " VALUES ('http://x/', 'completed', 'heuristic', 5, 't', 't')")
    assert migrations.migrate(path) == [v for v, _, _ in migrations.MIGRATIONS]
    assert migrations.migrate(path) == []  # idempotent
    assert migrations.current_version(path) == migrations.LATEST
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT url, session_id, options FROM runs").fetchone() == ("http://x/", None, None)
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='audit_log'").fetchone()


def test_failed_migration_is_rolled_back(tmp_path, monkeypatch):
    path = tmp_path / "m.sqlite3"
    migrations.migrate(path)

    def broken(db):
        db.execute("CREATE TABLE half_done (x INTEGER)")
        raise RuntimeError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS", [*migrations.MIGRATIONS, (migrations.LATEST + 1, "broken", broken)])
    with pytest.raises(RuntimeError):
        migrations.migrate(path)
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='half_done'").fetchone()
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == migrations.LATEST
