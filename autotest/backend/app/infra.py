"""Read-only infrastructure checks for a run's target, before exploring starts.

What is checked, and how:

* **DNS**: the host name resolves; to which addresses, and whether they are internal (private) addresses,
  which from outside the company network usually means a VPN is needed.
* **Network policy**: AutoTest's own egress guard (SSRF protection) allows the connection. A private address
  outside ``AUTOTEST_ALLOWED_PRIVATE_NETS`` is refused here exactly as the browser's connection would be.
* **TCP**: the target port accepts a connection (only that port: AutoTest never scans other ports).
* **TLS** (https): the certificate chain verifies for the host name; days until it expires.
* **HTTP**: a GET of the start URL; status and response time.
* **Health endpoints**: GET of a few well-known paths on the same origin (``/health``, ``/actuator/health`` ...).
  A 404 means "not present", not a failure. When one answers with a status document, what it says about
  its components (database, cache, disk) is reported **as the application reports it**. AutoTest never
  connects to a database or any other internal service itself, so it cannot check them independently.
* **Backend APIs**: during exploring, the API requests the application itself makes (fetch/XHR) are recorded
  passively with their status and time (``ApiLog``); no request is added.

Every connection goes to an address the egress policy vetted (no second DNS lookup in between), and only GET
requests are sent. Nothing here sends credentials or cookies.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from . import egress, locators, tlspin

HEALTH_PATHS = ("/health", "/healthz", "/actuator/health", "/api/health", "/status")
TIMEOUT_S = 5.0
SLOW_MS = 2000
CERT_WARN_DAYS = 14
MAX_BODY = 64 * 1024
USER_AGENT = "AutoTest-infra-check"
# Certificate faults every trust store agrees on; anything else (an unknown or self-signed issuer) may be a company
# CA that the browser trusts and Python does not, so it is a warning, not a failure.
_DEFINITE_CERT_FAULTS = {10: "the certificate has expired", 62: "the certificate is for another host name",
                         9: "the certificate is not valid yet"}


def tls_context() -> ssl.SSLContext:
    """System trust store, the certifi bundle (public CAs; some Python builds have no system store) and
    AUTOTEST_CA_BUNDLE (a PEM file with the company's own CA certificates), when present."""
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        pass
    extra = os.getenv("AUTOTEST_CA_BUNDLE")
    if extra:
        ctx.load_verify_locations(extra)
    return ctx


def _unverified() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _check(name: str, status: str, detail: str, ms: float | None = None, **extra) -> dict[str, Any]:
    out = {"name": name, "status": status, "detail": detail}
    if ms is not None:
        out["ms"] = round(ms)
    out.update(extra)
    return out


class _VettedHTTP(http.client.HTTPConnection):
    """HTTP(S) to one already-vetted address, with the real host name for Host / SNI / certificate checks."""

    def __init__(self, host: str, port: int, ip: str, tls: ssl.SSLContext | None, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._ip, self._tls = ip, tls

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._tls.wrap_socket(sock, server_hostname=self.host) if self._tls else sock


def _get(host: str, port: int, ip: str, tls: bool, path: str, verify: bool = True) -> tuple[int, dict[str, str], bytes, float]:
    """One GET, no cookies or credentials. `verify=False` only after the certificate check has already reported
    why Python could not verify it, so the server itself can still be checked."""
    ctx = (tls_context() if verify else _unverified()) if tls else None
    conn = _VettedHTTP(host, port, ip, ctx, TIMEOUT_S)
    started = time.monotonic()
    try:
        conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"})
        resp = conn.getresponse()
        body = resp.read(MAX_BODY)
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body, (time.monotonic() - started) * 1000
    finally:
        conn.close()


def _components(body: bytes) -> dict[str, str]:
    """{'db': 'UP', 'redis': 'DOWN'} from Spring Boot actuator / common health JSON, else {}."""
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    parts = doc.get("components") or doc.get("details") or doc.get("checks") or {}
    out: dict[str, str] = {}
    if isinstance(parts, dict):
        for name, value in list(parts.items())[:20]:
            status = value.get("status") if isinstance(value, dict) else value
            if isinstance(status, (str, bool)):
                out[str(name)[:40]] = str(status)[:20]
    elif isinstance(parts, list):
        for item in parts[:20]:
            if isinstance(item, dict) and item.get("name"):
                out[str(item["name"])[:40]] = str(item.get("status", "?"))[:20]
    return out


def _overall(body: bytes) -> str | None:
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return None
    if isinstance(doc, dict) and isinstance(doc.get("status"), (str, bool)):
        return str(doc["status"])
    return None


_BAD = {"down", "out_of_service", "fail", "failed", "error", "unhealthy", "false", "critical"}


def check(url: str, health_paths: tuple[str, ...] | list[str] | None = None) -> dict[str, Any]:
    """Run the checks in order; later ones are skipped (status not_checked) when an earlier one fails."""
    parts = urlsplit(url)
    host, tls = parts.hostname or "", parts.scheme == "https"
    port = parts.port or (443 if tls else 80)
    checks: list[dict[str, Any]] = []
    out = {"target": f"{parts.scheme}://{parts.netloc}", "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "checks": checks, "not_checked": [
               "Database and other internal services: AutoTest never connects to them; only what the "
               "application's own health endpoint reports is shown.",
               "Other ports and hosts: only the target's own port is contacted (no port scanning)."]}

    def skip(*names: str) -> dict[str, Any]:
        for n in names:
            checks.append(_check(n, "not_checked", "Skipped: an earlier check failed."))
        return out

    # DNS
    started = time.monotonic()
    try:
        addrs = egress.resolve(host, port)
    except OSError as exc:
        checks.append(_check("DNS", "failed", f"{host} does not resolve ({exc.strerror or exc}). An internal host name "
                             "usually needs the company VPN or office network, or its DNS server.",
                             (time.monotonic() - started) * 1000))
        return skip("Network policy", "TCP", *(["TLS"] if tls else []), "HTTP", "Health endpoints")
    classes = {str(a): egress.address_class(a) for a in addrs}
    internal = any(c == "private" for c in classes.values())
    checks.append(_check(
        "DNS", "ok", f"{host} resolves to {', '.join(f'{a} ({c})' for a, c in classes.items())}." +
        (" Internal address: reachable only from the company network or VPN." if internal else ""),
        (time.monotonic() - started) * 1000, addresses=list(classes), internal=internal))

    # egress policy
    ip, why = egress.EgressPolicy.for_target(host).vet(host, port)
    if why:
        checks.append(_check("Network policy", "failed", f"AutoTest's egress guard refuses this target: {why}. "
                             "An administrator can allow an internal range with AUTOTEST_ALLOWED_PRIVATE_NETS."))
        return skip("TCP", *(["TLS"] if tls else []), "HTTP", "Health endpoints")
    checks.append(_check("Network policy", "ok", f"Connections to {ip} are allowed by the egress guard."))

    # TCP
    started = time.monotonic()
    try:
        socket.create_connection((str(ip), port), TIMEOUT_S).close()
    except OSError as exc:
        checks.append(_check("TCP", "failed", f"Port {port} on {ip} did not accept a connection "
                             f"({exc.strerror or exc}). The service may be down, or a firewall/VPN may block it.",
                             (time.monotonic() - started) * 1000))
        return skip(*(["TLS"] if tls else []), "HTTP", "Health endpoints")
    checks.append(_check("TCP", "ok", f"Port {port} accepts connections.", (time.monotonic() - started) * 1000))

    # TLS
    verified = True
    if tls:
        started = time.monotonic()
        try:
            with socket.create_connection((str(ip), port), TIMEOUT_S) as raw, \
                    tls_context().wrap_socket(raw, server_hostname=host) as s:
                cert, version = s.getpeercert(), s.version()
            ms = (time.monotonic() - started) * 1000
            expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), timezone.utc)
            days = (expires - datetime.now(timezone.utc)).days
            issuer = dict(x[0] for x in cert.get("issuer", ())).get("organizationName") or \
                dict(x[0] for x in cert.get("issuer", ())).get("commonName", "?")
            checks.append(_check("TLS", "warning" if days < CERT_WARN_DAYS else "ok",
                                 f"Certificate valid for {host}, issued by {issuer}, expires in {days} days "
                                 f"({expires.date()}); {version}.", ms, expires_in_days=days))
        except ssl.SSLCertVerificationError as exc:
            ms = (time.monotonic() - started) * 1000
            fault = _DEFINITE_CERT_FAULTS.get(exc.verify_code)
            verified = False  # the HTTP check below then reads the page without verifying again
            if exc.verify_code in (62, 64) and tlspin.listed(url):  # host / IP name mismatch on a listed server
                try:
                    tlspin.verified_certificate(url)
                except tlspin.TlsPinError as pin_exc:
                    checks.append(_check("TLS", "failed", f"Listed in AUTOTEST_TLS_NAME_EXCEPTIONS, but {pin_exc}. "
                                         "AutoTest never continues past such a certificate.", ms))
                    return skip("HTTP", "Health endpoints")
                checks.append(_check("TLS", "warning", f"Certificate name not checked: {host}:{port} is listed in "
                                     "AUTOTEST_TLS_NAME_EXCEPTIONS. The certificate is genuine (chain and dates "
                                     f"verified) but issued for another name ({exc.verify_message}). The browser "
                                     "accepts only this certificate's key; use the server's real host name to "
                                     "remove the exception.", ms, name_exception=True))
            elif fault:
                checks.append(_check("TLS", "failed", f"The certificate does not verify: {fault}. Browsers refuse "
                                     "the site with a security warning; AutoTest never continues past it.", ms))
                return skip("HTTP", "Health endpoints")
            else:
                checks.append(_check("TLS", "warning", f"Python could not verify the certificate ({exc.verify_message}). "
                                     "If the site uses a company certificate authority, the browser may still trust it; "
                                     "set AUTOTEST_CA_BUNDLE to that CA's PEM file to verify it here. Exploring will show "
                                     "whether the browser accepts it.", ms))
        except (OSError, ssl.SSLError, KeyError, ValueError) as exc:
            checks.append(_check("TLS", "failed", f"TLS handshake failed: {exc}.", (time.monotonic() - started) * 1000))
            return skip("HTTP", "Health endpoints")

    # HTTP
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        status, headers, _body, ms = _get(host, port, str(ip), tls, path, verified)
        level = "failed" if status >= 500 else "warning" if status >= 400 or ms > SLOW_MS else "ok"
        where = f" -> {locators.id_free_path(urlsplit(headers['location']).path or '/')}" if "location" in headers else ""
        checks.append(_check("HTTP", level, f"GET {parts.path or '/'} answered {status}{where} in {round(ms)} ms"
                             + (f" (slower than {SLOW_MS} ms)" if ms > SLOW_MS else "") + ".", ms, http_status=status))
    except (OSError, http.client.HTTPException) as exc:
        checks.append(_check("HTTP", "failed", f"GET {parts.path or '/'} failed: {exc}."))
        return skip("Health endpoints")

    # health endpoints
    found = []
    for hp in health_paths if health_paths is not None else HEALTH_PATHS:
        try:
            status, headers, body, ms = _get(host, port, str(ip), tls, hp, verified)
        except (OSError, http.client.HTTPException):
            continue
        ctype = headers.get("content-type", "")
        if not (200 <= status < 300 or status == 503):
            continue  # not there (404), not public (401/403, redirect to sign-in), or not a health check
        if "json" not in ctype and not ("text/plain" in ctype and len(body) <= 100):
            continue  # a single-page app answers every path with its HTML shell: that is not a health check
        comps = _components(body) if "json" in ctype else {}
        overall = _overall(body) if "json" in ctype else body.decode("utf-8", "replace").strip()[:20] or None
        bad = [n for n, v in comps.items() if v.lower() in _BAD]
        level = "failed" if status == 503 or (overall and overall.lower() in _BAD) or bad else "ok"
        text = f"GET {hp} answered {status}" + (f", status {overall}" if overall else "") + \
            (f"; components as reported by the application: " + ", ".join(f"{n} {v}" for n, v in comps.items())
             if comps else "") + "."
        found.append(_check(f"Health {hp}", level, text, ms, components=comps))
    if found:
        checks.extend(found)
    else:
        checks.append(_check("Health endpoints", "not_checked",
                             "No public health endpoint found (" + ", ".join(health_paths or HEALTH_PATHS) + ")."))
    return out


# ---- backend API calls seen while exploring -----------------------------------------------------------------
@dataclass
class ApiLog:
    """API requests (fetch/XHR) the application made while AutoTest explored it, grouped by method and id-free
    path. Requests the read-only guard aborted are AutoTest's doing and are not counted as failures."""
    origin: str
    calls: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    limit: int = 300

    def attach(self, context) -> None:
        context.on("requestfinished", self._finished)
        context.on("requestfailed", self._failed)

    def _key(self, request) -> tuple[str, str] | None:
        if request.resource_type not in ("fetch", "xhr"):
            return None
        parts = urlsplit(request.url)
        if f"{parts.scheme}://{parts.netloc}" != self.origin:
            return None
        key = (request.method, locators.id_free_path(parts.path or "/"))
        if key not in self.calls and len(self.calls) >= self.limit:
            return None
        return key

    def _entry(self, key):
        return self.calls.setdefault(key, {"count": 0, "statuses": defaultdict(int), "ms": [], "failures": []})

    def _finished(self, request) -> None:
        key = self._key(request)
        if not key:
            return
        try:
            response = request.response()
            status = response.status if response else 0
            timing = request.timing
            ms = max(0.0, timing.get("responseEnd", -1)) if timing else 0.0
        except Exception:  # noqa: BLE001 - the page or context may be closing
            return
        e = self._entry(key)
        e["count"] += 1
        e["statuses"][status] += 1
        e["ms"].append(ms)

    def _failed(self, request) -> None:
        key = self._key(request)
        if not key:
            return
        reason = (request.failure or "")[:80]
        if "ERR_FAILED" in reason or "ERR_ABORTED" in reason:  # aborted by AutoTest's guard or by navigation
            return
        e = self._entry(key)
        e["count"] += 1
        e["failures"].append(reason)

    def summary(self) -> dict[str, Any]:
        rows = []
        for (method, path), e in self.calls.items():
            ms = sorted(e["ms"])
            errors = sum(n for s, n in e["statuses"].items() if s >= 500) + len(e["failures"])
            client = sum(n for s, n in e["statuses"].items() if 400 <= s < 500 and s not in (401, 403, 404))
            rows.append({"method": method, "path": path, "count": e["count"], "statuses": dict(e["statuses"]),
                         "median_ms": round(ms[len(ms) // 2]) if ms else None, "max_ms": round(ms[-1]) if ms else None,
                         "server_errors": errors, "client_errors": client, "failures": e["failures"][:3],
                         "slow": bool(ms) and ms[-1] > SLOW_MS})
        rows.sort(key=lambda r: (-(r["server_errors"]), -r["client_errors"], -int(r["slow"]), r["path"]))
        return {"endpoints": rows, "total_calls": sum(r["count"] for r in rows),
                "with_errors": sum(1 for r in rows if r["server_errors"]),
                "slow": sum(1 for r in rows if r["slow"])}
