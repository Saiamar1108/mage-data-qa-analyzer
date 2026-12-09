"""Certificate name exceptions (AUTOTEST_TLS_NAME_EXCEPTIONS).

An internal app reached by IP address presents its genuine certificate issued for another name. For a listed
host:port only, AutoTest verifies the chain and dates, then lets the browser accept exactly that certificate's key.
Unlisted servers, other keys at the listed address and certificates that do not verify are refused as before.

A local HTTPS server with certificates made here stands in for the app: a test CA (trusted through
AUTOTEST_CA_BUNDLE), a certificate for "app.internal.test" served at 127.0.0.1, one with another key, and an
expired one.
"""
from __future__ import annotations

import datetime as dt
import http.server
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from playwright.sync_api import sync_playwright

from app import codegen, executor, infra, tlspin
from app.explorer import explore
from app.generator import generate

PAGE = b"""<!doctype html><html><head><title>Pinned app</title></head><body><h1>Pinned app</h1>
<button onclick="document.getElementById('o').textContent='Panel opened'">Open panel</button><p id=o></p>
</body></html>"""


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(subject, issuer, key, signer, *, ca=False, days=(-1, 30), san=None):
    now = dt.datetime.now(dt.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(_name(subject)).issuer_name(_name(issuer))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now + dt.timedelta(days=days[0])).not_valid_after(now + dt.timedelta(days=days[1]))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if san:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    return b.sign(signer, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("AutoTest test CA", "AutoTest test CA", ca_key, ca_key, ca=True)
    (d / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    out = {"dir": d, "ca": d / "ca.pem"}
    for label, days in (("good", (-1, 30)), ("other_key", (-1, 30)), ("expired", (-30, -1))):
        key = ec.generate_private_key(ec.SECP256R1())
        cert = _cert("app.internal.test", "AutoTest test CA", key, ca_key, days=days, san="app.internal.test")
        (d / f"{label}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        out[label] = d / f"{label}.pem"
        out[label + "_der"] = cert.public_bytes(serialization.Encoding.DER)
    return out


def _serve(certfile):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"https://127.0.0.1:{port}/"


@pytest.fixture
def listed(pki, monkeypatch):
    """Serve `label`'s certificate and list its address; returns the URL."""
    servers = []

    def start(label, list_it=True):
        server, url = _serve(pki[label])
        servers.append(server)
        monkeypatch.setenv("AUTOTEST_CA_BUNDLE", str(pki["ca"]))
        if list_it:
            monkeypatch.setenv("AUTOTEST_TLS_NAME_EXCEPTIONS", url.split("//")[1].rstrip("/"))
        tlspin._cache.clear()
        return url
    yield start
    for s in servers:
        s.shutdown()
    tlspin._cache.clear()


def _load(url, args):
    with sync_playwright() as p:
        b = p.chromium.launch(args=args)
        try:
            pg = b.new_page()
            pg.goto(url, timeout=15000)
            return pg.title()
        except Exception as exc:  # noqa: BLE001
            return str(exc).splitlines()[0]
        finally:
            b.close()


@pytest.mark.parametrize("value, ok", [
    ("10.0.0.5:8443", True), ("10.0.0.5:8443, app.local:443", True),
    ("*.example.com:443", False), ("10.0.0.5", False), ("10.0.0.0/24:8443", False), ("host:https", False),
])
def test_only_exact_host_port_entries_are_accepted(monkeypatch, value, ok):
    monkeypatch.setenv("AUTOTEST_TLS_NAME_EXCEPTIONS", value)
    if ok:
        assert "10.0.0.5:8443" in tlspin.exceptions()
    else:
        with pytest.raises(tlspin.TlsPinError):
            tlspin.exceptions()


def test_unlisted_server_is_refused_as_before(listed):
    url = listed("good", list_it=False)
    assert tlspin.launch_args(url) == []
    assert "ERR_CERT" in _load(url, [])
    tls = next(c for c in infra.check(url)["checks"] if c["name"] == "TLS")
    assert tls["status"] == "warning" and not tls.get("name_exception")


def test_listed_server_loads_and_the_check_says_so(listed):
    url = listed("good")
    args = tlspin.launch_args(url)
    assert len(args) == 1 and args[0].startswith("--ignore-certificate-errors-spki-list=")
    assert _load(url, args) == "Pinned app"
    tls = next(c for c in infra.check(url)["checks"] if c["name"] == "TLS")
    assert tls["status"] == "warning" and tls["name_exception"]
    assert "AUTOTEST_TLS_NAME_EXCEPTIONS" in tls["detail"]


def test_another_certificate_at_the_listed_address_is_refused(listed, pki):
    url = listed("other_key")
    old_pin = tlspin.spki_pin(pki["good_der"])  # the key that was verified before
    assert old_pin != tlspin.spki_pin(pki["other_key_der"])
    assert "ERR_CERT" in _load(url, [f"--ignore-certificate-errors-spki-list={old_pin}"])


def test_a_listed_server_whose_certificate_does_not_verify_gets_no_exception(listed):
    url = listed("expired")
    assert tlspin.launch_args(url) == []
    with pytest.raises(tlspin.TlsPinError):
        tlspin.verified_certificate(url)
    tls = next(c for c in infra.check(url)["checks"] if c["name"] == "TLS")
    assert tls["status"] == "failed"
    assert "ERR_CERT" in _load(url, [])


def test_explore_and_generated_tests_work_on_a_listed_server(listed, tmp_path):
    url = listed("good")
    origin = url.rstrip("/")
    screens = explore(url, origin, tmp_path / "screens", max_screens=5)
    assert screens[0].title == "Pinned app" and not screens[0].error
    screens, cases, _w = generate(screens, None, lambda m: None)
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    assert picked
    suite = codegen.build_suite(picked, screens, origin, tmp_path / "suite")
    assert "CERT_PIN" in (suite / "conftest.py").read_text()
    results, _ = executor.execute(suite, picked, timeout_s=300, write_mode="read_only", origin=origin)
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad
