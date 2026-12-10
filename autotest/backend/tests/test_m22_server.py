"""Server hardening (phase 4 of the credentials plan): the API answers internal addresses only, and secrets
are painted over in screenshots and removed from saved page HTML, logs and every text file of a run."""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from app import executor, masking
from app.credentials import secret_name
from app.netaccess import ClientPolicy, NetworkConfigError, parse_address, parse_networks
from app.safety import SENSITIVE_INPUT_PATTERN

BACKEND = Path(__file__).resolve().parent.parent


# ---- internal network only ------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["0.0.0.0/0", "::/0", "8.8.8.0/24", "100.64.0.0/10", "10.0.0.0/8,1.1.1.1",
                                   "2001:4860::/32", "not-an-ip"])
def test_public_or_invalid_ranges_are_refused(value):
    with pytest.raises(NetworkConfigError):
        parse_networks(value, "AUTOTEST_ALLOWED_CLIENTS")


def test_internal_ranges_are_accepted():
    nets = parse_networks("10.20.0.0/16, 192.168.1.5, 172.16.0.0/12, fd00::/8, 127.0.0.1, ::1", "X")
    assert len(nets) == 6


def test_forwarded_for_is_believed_only_from_a_trusted_proxy():
    policy = ClientPolicy(tuple(parse_networks("10.20.0.0/16", "c")), tuple(parse_networks("10.0.0.2", "p")))
    # an outsider claiming an allowed address is still the outsider
    assert policy.refusal("8.8.8.8", "10.20.0.7")
    # the proxy's own hop and the outsider's forged first hop are skipped: the right-most untrusted hop counts
    assert str(policy.client_address("10.0.0.2", "10.20.0.7, 8.8.8.8")) == "8.8.8.8"
    assert policy.refusal("10.0.0.2", "10.20.0.7, 8.8.8.8")
    assert policy.refusal("10.0.0.2", "10.20.0.9") is None
    assert policy.refusal("10.0.0.2", "garbage") and policy.refusal(None, None)
    assert str(parse_address("::ffff:10.20.0.3")) == "10.20.0.3"
    assert policy.refusal("::ffff:10.20.0.3", None) is None


def test_api_refuses_addresses_outside_the_allowed_networks(api, monkeypatch):
    from fastapi.testclient import TestClient

    _client, main = api
    for peer in ("8.8.8.8", "10.20.0.7"):  # default: this machine only
        r = TestClient(main.app, client=(peer, 40000)).get("/api/health")
        assert r.status_code == 403 and "not allowed" in r.json()["error"]["message"]
    outsider = TestClient(main.app, client=("8.8.8.8", 40000))
    assert outsider.get("/api/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
    assert outsider.post("/api/credentials", json={}).status_code == 403
    assert outsider.get("/api/credentials").status_code == 403
    monkeypatch.setattr(main, "CLIENTS", ClientPolicy(tuple(parse_networks("10.20.0.0/16", "c"))))
    assert TestClient(main.app, client=("10.20.0.7", 40000)).get("/api/health").status_code == 200
    assert TestClient(main.app, client=("127.0.0.1", 40000)).get("/api/health").status_code == 403


def _start_api(tmp_path, **env) -> subprocess.CompletedProcess:
    code = ("from fastapi.testclient import TestClient\nimport app.main as m\n"
            "c = TestClient(m.app, client=('127.0.0.1', 1), base_url='http://localhost')\n"
            "r = c.get('/')\nprint(r.status_code, r.headers.get('content-type'), 'id=\"root\"' in r.text)\n")
    full = {**os.environ, "AUTOTEST_DATA_DIR": str(tmp_path), "AUTOTEST_EMBEDDED_WORKER": "0", **env}
    return subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=full, capture_output=True, text=True,
                          timeout=60)


def test_server_will_not_start_open_to_the_internet(tmp_path):
    done = _start_api(tmp_path, AUTOTEST_ALLOWED_CLIENTS="0.0.0.0/0")
    assert done.returncode != 0 and "not an internal range" in done.stderr


def test_the_api_serves_the_built_dashboard_on_its_own_port(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    done = _start_api(tmp_path / "data", AUTOTEST_UI_DIST=str(dist))
    assert done.returncode == 0 and done.stdout.split() == ["200", "text/html;", "charset=utf-8", "True"], done.stderr


# ---- masking -------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Password", "user_passwd", "API key", "api-key", "Access token", "client_secret",
                                  "Private key", "Passphrase", "auth", "One-time code", "PIN", "Credential"])
def test_masked_names_cover_every_name_autotest_treats_as_secret(name):
    assert masking.SENSITIVE_FIELD_RE.search(name)
    assert secret_name(name) or SENSITIVE_INPUT_PATTERN.search(name) or name in ("api-key", "user_passwd")


SECRET = "s3cr3t-Host_value"
PAGE = f"""<!doctype html><html><body style="margin:0;font:16px sans-serif">
<form>
<p><label for="host">Database host</label> <input id="host" style="width:300px;height:30px"></p>
<p><label for="pw">Password</label> <input id="pw" type="password" style="width:300px;height:30px"></p>
<p><label for="tok">Access token</label> <input id="tok" value="tok_live_123456" style="width:300px;height:30px"></p>
<p><label for="q">Search</label> <input id="q" style="width:300px;height:30px;background:#fff"></p>
</form>
<p id="echo" style="font-size:24px">Connected to {SECRET} as reader</p>
<script>  // like React: the value attribute follows what is typed
for (const i of document.querySelectorAll('input')) i.addEventListener('input', () => i.setAttribute('value', i.value));
</script></body></html>"""

PIXEL_JS = """async ([png, points]) => {
  const img = new Image(); img.src = 'data:image/png;base64,' + png; await img.decode();
  const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
  const g = c.getContext('2d'); g.drawImage(img, 0, 0);
  return points.map(([x, y]) => Array.from(g.getImageData(x, y, 1, 1).data.slice(0, 3)));
}"""


def test_screenshot_and_page_html_hide_secret_fields_and_typed_values():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 800, "height": 400})
        page.set_content(PAGE)
        page.fill("#host", SECRET)
        page.fill("#pw", "Pa55word!")
        page.fill("#q", "hello")
        png = masking.screenshot(page, None, [SECRET, "Pa55word!"])
        centre = lambda sel: (lambda b: [int(b["x"] + b["width"] / 2), int(b["y"] + b["height"] / 2)])(  # noqa: E731
            page.locator(sel).bounding_box())
        points = [centre(s) for s in ("#host", "#pw", "#tok", "#echo", "#q")]
        colours = page.evaluate(PIXEL_JS, [base64.b64encode(png).decode(), points])
        html = masking.masked_html(page, [SECRET, "Pa55word!"])
        live = page.input_value("#host")
        leftover = page.locator(f"[{masking.MASK_ATTR}]").count()
        browser.close()
    magenta = [255, 0, 255]
    assert colours[:4] == [magenta] * 4, colours  # typed secret, password, token field, echoed value
    assert colours[4] != magenta  # an ordinary field stays visible
    for value in (SECRET, "Pa55word!", "tok_live_123456"):
        assert value not in html
    assert 'value="hello"' in html  # only sensitive fields are emptied
    assert live == SECRET and leftover == 0  # masking leaves the page under test as it was


def test_scrub_covers_encoded_forms():
    value = 'p@ss w"rd/1'
    text = f"u=x&p=p%40ss+w%22rd%2F1 url=/a?p=p%40ss%20w%22rd%2F1 json={json.dumps({'p': value})} raw={value}"
    clean = masking.scrub(text, [value, "ab"])
    assert "w%22rd" not in clean and 'w\\"rd' not in clean and value not in clean
    assert clean.count(masking.REDACTED) == 4


def test_every_text_file_of_a_run_is_scrubbed(tmp_path):
    (tmp_path / "test_generated.py").write_text("def test_a(page):\n    page.fill('#t', secret('AUTOTEST_TOKEN'))\n")
    (tmp_path / "junit-attempt-1.xml").write_text("<failure>expected tok%3Dabc%2Fdef got tok=abc/def</failure>")
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "TC-001.html").write_text("<input value='tok=abc/def'>")
    secrets = executor._secret_values(tmp_path, {"AUTOTEST_TOKEN": "tok=abc/def", "AUTOTEST_LOCALE": "en-US"})
    assert secrets == ["tok=abc/def"]
    executor._scrub_files(tmp_path, secrets)
    for f in tmp_path.rglob("*.xml"), tmp_path.rglob("*.html"):
        for p in f:
            assert "abc" not in p.read_text()


def test_generated_suite_masks_typed_secrets_in_its_evidence(api, data_dir):
    """A generated test that types a secret into an ordinary text field and then fails: its screenshot is kept
    (with the field painted over), its HTML and log hold no value, and it keeps no trace."""
    from app import codegen
    from app.models import Element, LocatorSpec, Screen, TestCase, TestStep

    page = PAGE.replace("<form>", '<form onsubmit="return false">')
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            data = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        host = Element(id="S01-E01", kind="input", label="Database host", input_type="text",
                       locator=LocatorSpec(strategy="label", value="Database host"))
        save = Element(id="S01-E02", kind="button", label="Save connection",
                       locator=LocatorSpec(strategy="role", role="button", value="Save connection"))
        screen = Screen(id="S01", url=origin + "/conn.html", path="/conn.html", title="Conn", elements=[host, save])
        # a text another screen showed: a check the typing could have caused (re-checking the Save button, which
        # was already there, would be rejected as proving nothing)
        other = Screen(id="S02", url=origin + "/done.html", path="/done.html", title="Done", texts=["Connection saved"])
        case = TestCase(id="TC-001", title="Typed host can be saved", screen_id="S01", category="functional",
                        priority="P", status="approved", steps=[
                            TestStep(action="goto", screen_id="S01"),
                            TestStep(action="fill", element_id="S01-E01", secret_env="AUTOTEST_CRED_X_HOST"),
                            TestStep(action="expect_text", value="Connection saved")],
                        expected_result="The page says 'Connection saved'")  # it does not: the test fails
        suite = codegen.build_suite([case], [screen, other], origin, data_dir / "suite")
        results, output = executor.execute(suite, [case], timeout_s=120, max_retries=0, origin=origin,
                                           extra_env={"AUTOTEST_CRED_X_HOST": SECRET})
    finally:
        server.shutdown()
    result = results[0]
    assert result.outcome == "failed" and result.screenshot and not result.trace, (result, output)
    files = [p for p in suite.rglob("*") if p.is_file() and p.suffix != ".py"]
    assert any(p.suffix == ".html" for p in files) and any(p.suffix == ".png" for p in files)
    assert not [p.name for p in files if SECRET.encode() in p.read_bytes()]
    assert SECRET not in output and SECRET not in result.message
