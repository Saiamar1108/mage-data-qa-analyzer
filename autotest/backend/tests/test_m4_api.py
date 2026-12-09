import time

import pytest


@pytest.fixture()
def client(api):
    return api[0]



def _wait(client, run_id, stages, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["stage"] in stages and not run["busy"]:
            return run
        time.sleep(0.5)
    raise AssertionError(f"run stuck in {run['stage']}: {run['message']}")


def test_rejects_unauthorized_and_production(client):
    assert client.post("/api/runs", json={"url": "https://staging.example.com"}).status_code == 400
    assert client.post("/api/runs", json={"url": "https://prod.example.com", "authorized": True}).status_code == 400


def test_full_workflow_through_api(client, demo_url):
    run = client.post("/api/runs", json={"url": demo_url, "ai_mode": "heuristic", "max_screens": 6}).json()
    run = _wait(client, run["id"], {"awaiting_review", "failed"})
    assert run["stage"] == "awaiting_review", run["error"]
    assert len(run["screens"]) == 6 and run["test_cases"]

    # cannot execute before approval
    assert client.post(f"/api/runs/{run['id']}/execute").status_code == 409

    case = run["test_cases"][0]
    bad = client.patch(f"/api/runs/{run['id']}/test-cases/{case['id']}",
                       json={"steps": [{"action": "click", "element_id": "S99-E01"}]})
    assert bad.status_code == 422
    ok = client.patch(f"/api/runs/{run['id']}/test-cases/{case['id']}", json={"title": "Edited title", "priority": ""})
    assert ok.status_code == 200 and ok.json()["title"] == "Edited title"

    client.post(f"/api/runs/{run['id']}/test-cases/status", json={"status": "approved"})
    reject_id = run["test_cases"][1]["id"]
    client.post(f"/api/runs/{run['id']}/test-cases/status", json={"status": "rejected", "ids": [reject_id]})

    assert client.post(f"/api/runs/{run['id']}/execute").status_code == 202
    run = _wait(client, run["id"], {"completed", "failed"})
    assert run["stage"] == "completed", run["error"]
    # manual cases (e.g. the logout link) are listed for a tester and never executed
    automated = [c for c in run["test_cases"] if c.get("automation", "automated") == "automated"]
    assert run["summary"]["total"] == len(automated) - 1
    assert run["summary"]["manual"]["approved"] == len(run["test_cases"]) - len(automated)
    assert reject_id not in {r["test_case_id"] for r in run["results"]}
    assert "def test_TC_001" in client.get(f"/api/runs/{run['id']}/script").text
    report = client.get(f"/files/runs/{run['id']}/report.html")
    assert report.status_code == 200 and "Edited title" in report.text
    env = run["summary"]["environment"]  # what the tests really ran with (Phase 6)
    assert env["browser"] == "chromium" and env["version"] and env["viewport"] == {"width": 1280, "height": 800}
    assert f"chromium {env['version']}" in report.text and "viewport 1280x800" in report.text
    shot = next(r["screenshot"] for r in run["results"] if r["screenshot"])
    assert client.get(f"/files/runs/{run['id']}/{shot}").status_code == 200
