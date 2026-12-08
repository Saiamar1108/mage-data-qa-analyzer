"""Phase 7: attack scenarios. Each test names the attack it reproduces.

Already covered elsewhere (not repeated here): unsafe/ungrounded AI steps (test_m3), code injection into
generated scripts (test_m4_m5), artifact path traversal and log redaction (test_m13), destructive-action and
write-scope guards (test_m1/m8), credential handling (test_m6/m7).
"""

import http.server
import ipaddress
import socket
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from app import codegen, egress, explorer
from app.egress import EgressPolicy, EgressProxy, address_class
from app.executor import execute
from app.models import TestCase
from app.safety import UnsafeTargetError, validate_target

METADATA = "http://169.254.169.254/latest/meta-data/"


class _Site(http.server.BaseHTTPRequestHandler):
    """A hostile target: redirects into internal addresses and embeds them as subresources."""
    routes: dict = {}
    hits: list = []

    def do_GET(self):
        self.hits.append(self.path)
        status, headers, body = self.routes.get(self.path.split("?")[0], (404, {}, b"not found"))
        self.send_response(status)
        for k, v in {"Content-Type": "text/html", **headers}.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def _serve(routes: dict) -> tuple[str, list]:
    handler = type("H", (_Site,), {"routes": routes, "hits": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}", handler.hits


# ---- target validation (SSRF at run creation) ----------------------------------------------
@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/",  # cloud metadata
    "http://[fe80::1]/", "http://0.0.0.0:8000/", "http://224.0.0.1/",
    "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/", "http://100.64.0.1/", "http://[fd00::1]/",
    "http://[::ffff:169.254.169.254]/", "http://[::ffff:10.0.0.1]/", "http://[2002:a9fe:a9fe::1]/",  # wrapped forms
    "http://2852039166/", "http://0xa9fea9fe/", "http://0251.0376.0251.0376/",  # decimal/hex/octal 169.254.169.254
    "http://metadata.google.internal/computeMetadata/v1/",
])
def test_internal_and_metadata_targets_are_refused_even_when_authorized(url):
    with pytest.raises(UnsafeTargetError):
        validate_target(url, authorized=True)


def test_private_ranges_only_when_explicitly_allowed(monkeypatch):
    monkeypatch.setenv("AUTOTEST_ALLOWED_PRIVATE_NETS", "10.20.0.0/16")
    assert validate_target("http://10.20.3.4/", authorized=True).host == "10.20.3.4"
    with pytest.raises(UnsafeTargetError):
        validate_target("http://10.21.0.1/", authorized=True)
    with pytest.raises(UnsafeTargetError):  # allowing a private range never opens link-local/metadata
        monkeypatch.setenv("AUTOTEST_ALLOWED_PRIVATE_NETS", "169.254.0.0/16")
        validate_target(METADATA, authorized=True)


def test_local_targets_still_work():
    assert validate_target("http://127.0.0.1:8000/", authorized=False).is_local
    assert validate_target("http://localhost:5173/", authorized=False).is_local


def test_dns_answer_with_any_forbidden_address_is_refused(monkeypatch):
    """A name that resolves to a public *and* a metadata address must not be usable by picking the safe one."""
    def fake(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ("93.184.216.34", "169.254.169.254")]
    monkeypatch.setattr(egress.socket, "getaddrinfo", fake)
    ip, why = EgressPolicy(allow_loopback=False).vet("mixed.example", 80)
    assert ip is None and "169.254.169.254" in why
    with pytest.raises(UnsafeTargetError):
        validate_target("http://mixed.example/", authorized=True)


def test_address_classes():
    cls = lambda s: address_class(ipaddress.ip_address(s))  # noqa: E731
    assert cls("8.8.8.8") == "public" and cls("127.0.0.2") == "loopback" and cls("10.1.1.1") == "private"
    assert cls("169.254.169.254").startswith("forbidden") and cls("::ffff:169.254.169.254").startswith("forbidden")
    assert cls("::") .startswith("forbidden") and cls("255.255.255.255").startswith("forbidden")


# ---- the browser cannot be redirected into internal addresses -------------------------------
class _SiteIsPublic(EgressPolicy):
    """Treat the test site (127.0.0.1) as if it were a public target: every other loopback name ('localhost')
    is then an internal address that must be refused, like a LAN host would be for a real public site."""

    def __init__(self):
        super().__init__(allow_loopback=False)

    def vet(self, host, port):
        return EgressPolicy(allow_loopback=True).vet(host, port) if host == "127.0.0.1" else super().vet(host, port)


def test_redirect_to_an_internal_server_is_refused_by_the_proxy():
    """Before Phase 7 the route guard never saw redirect hops: the browser followed /go to the internal server
    and loaded its page. Here the 'internal' server really listens; it must receive nothing."""
    internal, internal_hits = _serve({"/latest/meta-data": (200, {}, b"<title>INTERNAL SECRET</title>")})
    site, _ = _serve({"/go": (302, {"Location": internal.replace("127.0.0.1", "localhost") + "/latest/meta-data"}, b"")})
    with EgressProxy(_SiteIsPublic()) as proxy, sync_playwright() as pw:
        browser = pw.chromium.launch(proxy=proxy.playwright_proxy())
        page = browser.new_page()
        page.goto(site + "/go")
        title = page.title()
        browser.close()
    assert internal_hits == [] and "INTERNAL" not in title
    assert any(b.host == "localhost" for b in proxy.blocked)


def test_dns_rebinding_cannot_reach_a_forbidden_address(monkeypatch):
    """The proxy connects to the address it vetted. A name that 'rebinds' to loopback is refused when the browser
    connects, whatever it resolved to earlier."""
    internal, hits = _serve({"/": (200, {}, b"<title>INTERNAL</title>")})
    port = urlsplit(internal).port
    real = egress.resolve
    monkeypatch.setattr(egress, "resolve", lambda host, p=80: [ipaddress.ip_address("127.0.0.1")]
                        if host == "rebind.example" else real(host, p))
    with EgressProxy(EgressPolicy(allow_loopback=False)) as proxy, sync_playwright() as pw:
        browser = pw.chromium.launch(proxy=proxy.playwright_proxy())
        page = browser.new_page()
        page.goto(f"http://rebind.example:{port}/")
        title = page.title()
        browser.close()
    assert hits == [] and title != "INTERNAL" and proxy.blocked[0].host == "rebind.example"


def test_exploration_reports_and_does_not_follow_internal_redirects(tmp_path):
    site, _ = _serve({
        "/": (200, {}, b'<title>Home</title><h1>Home</h1><a href="/go">Account</a><a href="/about">About</a>'
                       b'<img src="http://169.254.169.254/latest/meta-data/iam">'),
        "/go": (302, {"Location": METADATA}, b""),
        "/about": (200, {}, b"<title>About</title><h1>About</h1><a href='/'>Home</a>"),
    })
    warnings: list[str] = []
    screens = explorer.explore(site + "/", site, tmp_path, max_screens=5, warnings=warnings, interact=False)
    assert all(urlsplit(s.url).hostname == "127.0.0.1" for s in screens)
    assert any("egress guard" in w and "169.254.169.254" in w for w in warnings), warnings


def _case(n: int) -> TestCase:
    return TestCase(id=f"TC-{n:03d}", screen_id="S1", title=f"case {n}", category="functional", steps=[],
                    expected_result="-")


def test_execution_marks_a_test_blocked_when_the_egress_guard_interfered(tmp_path):
    site, _ = _serve({
        "/": (200, {}, b'<title>Home</title><h1>Home</h1><img src="http://169.254.169.254/x.png">'),
        "/go": (302, {"Location": METADATA}, b""),
    })
    suite = codegen.build_suite([], [], site, tmp_path / "tests")
    (suite / "test_generated.py").write_text('''from autotest_helpers import BASE_ORIGIN


def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/go")
    assert page.title() == "Instance metadata"


def test_TC_002(page):
    page.goto(BASE_ORIGIN + "/")
    assert page.title() == "Home"
''')
    results, _ = execute(suite, [_case(1), _case(2)], timeout_s=120, max_retries=0, origin=site)
    r1, r2 = results
    # failed only because the guard refused the connection: not verified, never a product failure or a pass
    assert r1.outcome == "blocked" and "egress guard" in r1.message, r1
    # the page itself works; the refused metadata image is logged, and the visible check really passed
    assert r2.outcome == "passed", r2.message
    assert any(e["category"] == "blocked" and "169.254.169.254" in e["message"] for e in r2.log_events)
    assert (suite / "environment.json").read_text().count('"egress_guard": true') == 1


# ---- served artifacts cannot run the target's scripts on AutoTest's origin --------------------
def test_saved_dom_and_report_are_served_inert(api):
    client, main = api
    rid = main.store.create_run("http://127.0.0.1:9/", "heuristic", 3)
    d = main.RUNS_DIR / str(rid)
    (d / "tests/artifacts/attempt-1").mkdir(parents=True)
    (d / "report.html").write_text("<p>report</p>")
    (d / "tests/artifacts/attempt-1/TC-001.html").write_text("<script>fetch('/api/runs',{method:'POST'})</script>")
    dom = client.get(f"/files/runs/{rid}/tests/artifacts/attempt-1/TC-001.html")
    assert dom.headers["content-security-policy"].startswith("sandbox") and "script" not in dom.headers[
        "content-security-policy"]
    report = client.get(f"/files/runs/{rid}/report.html").headers["content-security-policy"]
    assert "default-src 'none'" in report and "script-src" not in report  # no scripts at all
    assert dom.headers["x-frame-options"] == "DENY"


def test_artifact_csp_really_stops_scripts_in_chromium(api):
    """The header alone proves nothing: load a hostile DOM snapshot with it in a real browser."""
    from app.main import CSP_ARTIFACT
    site, _ = _serve({"/dom.html": (200, {"Content-Security-Policy": CSP_ARTIFACT},
                                    b"<title>inert</title><script>document.title='pwned'</script>")})
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto(site + "/dom.html")
        assert page.title() == "inert"
        browser.close()


# ---- the API cannot be driven by other websites through the user's browser -------------------
def test_dns_rebinding_host_is_refused(api):
    client, _ = api
    r = client.get("/api/runs", headers={"host": "rebind.evil.example:8000"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert client.get("/api/runs", headers={"host": "localhost:8000"}).status_code == 200
    assert client.get("/api/runs", headers={"host": "[::1]:8000"}).status_code == 200


def test_cross_site_state_changes_are_refused(api):
    client, main = api
    rid = main.store.create_run("http://127.0.0.1:9/", "heuristic", 3)
    # <form method=post action=http://localhost:8000/api/runs/1/execute>: no body, no preflight
    evil = client.post(f"/api/runs/{rid}/execute", headers={"origin": "https://evil.example"})
    assert evil.status_code == 403
    sandboxed = client.post(f"/api/runs/{rid}/cancel", headers={"origin": "null"})
    assert sandboxed.status_code == 403
    no_origin = client.post(f"/api/runs/{rid}/cancel", headers={"sec-fetch-site": "cross-site"})
    assert no_origin.status_code == 403
    ui = client.post("/api/runs", json={"url": "http://127.0.0.1:9/", "max_screens": 1},
                     headers={"origin": "http://localhost:5173"})
    assert ui.status_code == 201
    cli = client.post(f"/api/runs/{rid}/test-cases/status", json={"status": "approved"})  # curl: no Origin
    assert cli.status_code == 200


@pytest.mark.parametrize("method,blocked", [("GET", False), ("QUERY", False), ("HEAD", False),
                                            ("POST", True), ("PUT", True), ("PATCH", True), ("DELETE", True)])
def test_read_only_mode_allows_only_safe_methods(method, blocked):
    """QUERY (a GET with a body, defined safe by the IETF) carries product listings on real shops."""
    from app.safety import request_decision
    reason = request_decision(method, "https://shop.example/api/products", "fetch", "https://shop.example", [])
    assert bool(reason) is blocked, reason


def test_cdn_edge_requests_are_blocked_but_not_application_writes():
    from app.safety import is_telemetry_url, request_decision
    url = "https://shop.example/cdn-cgi/challenge-platform/h/g/jsd/oneshot/abc"
    assert request_decision("POST", url, "xhr", "https://shop.example", [])  # never let through
    assert is_telemetry_url(url) and not is_telemetry_url("https://shop.example/api/cart")
