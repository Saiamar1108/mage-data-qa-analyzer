"""POST requests the operator lists as reads (AUTOTEST_READ_POSTS).

The Mage Data app fetches its license list with POST /mage/License/getAllLicenseList. Read-only exploring blocked
it, so the page showed no data and its menu button looked like a save. A listed path (exact, same site) is let
through in exploring and in the generated tests; every other POST stays blocked, and destructive paths can never
be listed.
"""
from __future__ import annotations

import http.server
import json
import socket
import socketserver
import threading

import pytest

from app import codegen, executor, safety
from app.explorer import explore
from app.generator import generate
from app.safety import validate_target

PAGE = b"""<!doctype html><html><head><title>Licenses</title></head><body><h1>Licenses</h1>
<ul id=list></ul><p id=st></p>
<script>
fetch('/api/licenses/list', {method: 'POST', body: '{}'}).then(r => r.json()).then(rows => {
  document.getElementById('list').innerHTML = rows.map(r => '<li>' + r + '</li>').join('');
}).catch(() => { document.getElementById('st').textContent = 'Could not load licenses'; });
</script></body></html>"""

SAVES: list[str] = []
LIST_CALLS: list[str] = []


def _serve():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/licenses.html" else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE if self.path == "/licenses.html" else b"not found")

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            (LIST_CALLS if self.path == "/api/licenses/list" else SAVES).append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(["Masking - 25 users", "Discovery - 10 users"]).encode())

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


@pytest.fixture(scope="module")
def site():
    server, port = _serve()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


def test_entries_must_be_exact_safe_paths(monkeypatch):
    for bad in ("/api/*", "api/list", "/api/list?x=1", "/account/logout", "/api/payment/list", "/api/order/delete"):
        monkeypatch.setenv("AUTOTEST_READ_POSTS", bad)
        with pytest.raises(safety.ReadPostError):
            safety.read_posts()
    monkeypatch.setenv("AUTOTEST_READ_POSTS", " /api/licenses/list , /mage/authtype ")
    assert safety.read_posts() == {"/api/licenses/list", "/mage/authtype"}


def test_only_the_listed_post_gets_through(monkeypatch):
    origin = "http://127.0.0.1:9"
    monkeypatch.setenv("AUTOTEST_READ_POSTS", "/api/licenses/list")
    assert safety.request_decision("POST", origin + "/api/licenses/list", "fetch", origin, []) is None
    assert safety.request_decision("POST", origin + "/api/licenses/save", "fetch", origin, [])
    assert safety.request_decision("PUT", origin + "/api/licenses/list", "fetch", origin, [])  # POST only
    assert safety.request_decision("POST", "http://other.test/api/licenses/list", "fetch", origin, [])
    monkeypatch.setenv("AUTOTEST_READ_POSTS", "")
    assert safety.request_decision("POST", origin + "/api/licenses/list", "fetch", origin, [])


def test_exploring_sees_the_data_only_when_listed(site, monkeypatch, tmp_path):
    target = validate_target(f"{site}/licenses.html", authorized=False)
    monkeypatch.setenv("AUTOTEST_READ_POSTS", "")
    blocked = explore(target.url, target.origin, tmp_path / "a", max_screens=2)
    assert "Could not load licenses" in blocked[0].model_dump_json()
    monkeypatch.setenv("AUTOTEST_READ_POSTS", "/api/licenses/list")
    listed = explore(target.url, target.origin, tmp_path / "b", max_screens=2, coverage="full", time_budget_s=60)
    assert "Masking - 25 users" in listed[0].model_dump_json()
    assert not SAVES


def test_generated_tests_get_the_listed_post_and_nothing_else(site, monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOTEST_READ_POSTS", "/api/licenses/list")
    target = validate_target(f"{site}/licenses.html", authorized=False)
    screens = explore(target.url, target.origin, tmp_path / "s", max_screens=2, coverage="full", time_budget_s=60)
    screens, cases, _w = generate(screens, None, lambda m: None, coverage="full")
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    before = len(LIST_CALLS)
    suite = codegen.build_suite(picked, screens, target.origin, tmp_path / "suite")
    results, _ = executor.execute(suite, picked, timeout_s=300, write_mode="read_only", origin=target.origin)
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad
    assert len(LIST_CALLS) > before  # the tests' own browser got the listed read through
    assert not SAVES
