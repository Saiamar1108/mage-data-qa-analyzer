"""Phase 8c: read-only infrastructure checks (DNS, egress policy, TCP, HTTP, health endpoints) and the backend API
calls an application makes while it is explored."""
from __future__ import annotations

import http.server
import json
import socket
import socketserver
import threading
import time

import pytest

from app import infra
from app.explorer import explore
from app.safety import validate_target


def _serve(routes: dict[str, tuple[int, str, bytes]], fallback: tuple[int, str, bytes] | None = None):
    hits: list[tuple[str, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self):
            hits.append((self.command, self.path))
            path = self.path.split("?")[0]
            if path == "/api/slow":
                time.sleep(0.3)
            status, ctype, body = routes.get(path) or fallback or (404, "text/plain", b"not found")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _send

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port, hits


def _by_name(report):
    return {c["name"]: c for c in report["checks"]}


def test_a_healthy_target_and_what_its_health_endpoint_says_about_the_database():
    health = json.dumps({"status": "DOWN", "components": {"db": {"status": "DOWN"}, "diskSpace": {"status": "UP"}}})
    server, port, hits = _serve({"/": (200, "text/html", b"<h1>Home</h1>"),
                                 "/actuator/health": (503, "application/json", health.encode())})
    try:
        report = infra.check(f"http://127.0.0.1:{port}/")
    finally:
        server.shutdown()
    checks = _by_name(report)
    assert [c["status"] for c in report["checks"][:4]] == ["ok", "ok", "ok", "ok"]  # DNS, policy, TCP, HTTP
    assert "loopback" in checks["DNS"]["detail"] and "200" in checks["HTTP"]["detail"]
    h = checks["Health /actuator/health"]
    assert h["status"] == "failed" and h["components"] == {"db": "DOWN", "diskSpace": "UP"}
    assert "as reported by the application" in h["detail"]
    assert {m for m, _p in hits} == {"GET"}  # read-only
    assert any("never connects" in n for n in report["not_checked"])


def test_a_single_page_app_shell_is_not_mistaken_for_a_health_endpoint():
    server, port, _hits = _serve({}, fallback=(200, "text/html", b"<html><div id=root></div></html>"))
    try:
        report = infra.check(f"http://127.0.0.1:{port}/")
    finally:
        server.shutdown()
    checks = _by_name(report)
    assert checks["Health endpoints"]["status"] == "not_checked"
    assert not any(n.startswith("Health /") for n in checks)


def test_plain_text_ok_counts_and_a_404_is_not_a_failure():
    server, port, _hits = _serve({"/": (200, "text/html", b"hi"), "/healthz": (200, "text/plain", b"ok")})
    try:
        report = infra.check(f"http://127.0.0.1:{port}/")
    finally:
        server.shutdown()
    checks = _by_name(report)
    assert checks["Health /healthz"]["status"] == "ok"
    assert all(c["status"] != "failed" for c in report["checks"])


def test_a_closed_port_fails_tcp_and_skips_the_rest():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # closed again when the block ends: nothing listens there
    checks = _by_name(infra.check(f"http://127.0.0.1:{port}/"))
    assert checks["TCP"]["status"] == "failed" and "did not accept" in checks["TCP"]["detail"]
    assert checks["HTTP"]["status"] == "not_checked" and checks["Health endpoints"]["status"] == "not_checked"


def test_a_name_that_does_not_resolve_suggests_vpn_or_dns():
    checks = _by_name(infra.check("https://autotest-no-such-host.invalid/"))
    assert checks["DNS"]["status"] == "failed" and "VPN" in checks["DNS"]["detail"]
    assert checks["TCP"]["status"] == "not_checked" and checks["TLS"]["status"] == "not_checked"


def test_a_private_address_outside_the_allowed_ranges_is_refused_without_connecting(monkeypatch):
    monkeypatch.delenv("AUTOTEST_ALLOWED_PRIVATE_NETS", raising=False)
    started = time.monotonic()
    checks = _by_name(infra.check("http://10.255.255.1:8080/"))
    assert time.monotonic() - started < 2  # refused by policy, never connected (that address would hang)
    assert checks["DNS"]["internal"] is True and "VPN" in checks["DNS"]["detail"]
    assert checks["Network policy"]["status"] == "failed"
    assert "AUTOTEST_ALLOWED_PRIVATE_NETS" in checks["Network policy"]["detail"]
    assert checks["TCP"]["status"] == "not_checked"


def test_api_calls_made_while_exploring_are_recorded_with_their_problems(tmp_path, monkeypatch):
    monkeypatch.setattr(infra, "SLOW_MS", 200)
    page = b"""<html><body><h1>Dashboard</h1><p id=out></p><script>
    fetch('/api/items/12345').then(r => r.json()).then(d => { document.getElementById('out').textContent = d.n; });
    fetch('/api/broken'); fetch('/api/slow'); fetch('/api/missing');
    </script></body></html>"""
    server, port, _hits = _serve({"/": (200, "text/html", page),
                                  "/api/items/12345": (200, "application/json", b'{"n": "Twelve items"}'),
                                  "/api/broken": (500, "application/json", b'{"error": "db timeout"}'),
                                  "/api/slow": (200, "application/json", b"{}")})
    target = validate_target(f"http://127.0.0.1:{port}/", authorized=False)
    log = infra.ApiLog(target.origin)
    try:
        explore(target.url, target.origin, tmp_path, max_screens=2, interact=False, api_log=log)
    finally:
        server.shutdown()
    rows = {(r["method"], r["path"]): r for r in log.summary()["endpoints"]}
    assert ("GET", "/api/items/*") in rows  # database ids are folded out of the path
    assert rows[("GET", "/api/broken")]["server_errors"] >= 1
    assert rows[("GET", "/api/slow")]["slow"] is True
    assert rows[("GET", "/api/missing")]["statuses"] == {404: rows[("GET", "/api/missing")]["count"]}
    assert rows[("GET", "/api/missing")]["client_errors"] == 0  # a 404 is reported as a status, not an error
    summary = log.summary()
    assert summary["with_errors"] == 1 and summary["slow"] == 1
    assert list(rows)[0] == ("GET", "/api/broken")  # problems first


@pytest.mark.parametrize("body, expected", [
    (b'{"status": "UP", "components": {"db": {"status": "UP", "details": {}}}}', {"db": "UP"}),
    (b'{"status": "pass", "checks": [{"name": "postgres", "status": "pass"}]}', {"postgres": "pass"}),
    (b'{"status": "ok"}', {}),
    (b"not json", {}),
])
def test_health_documents_are_read_as_reported(body, expected):
    assert infra._components(body) == expected
