"""Certificate name exceptions: one listed server whose genuine certificate carries another name.

An internal application reached by IP address (``https://10.0.0.5:8443``) often presents its real
certificate, issued for its host name (``*.example.com``). Browsers refuse it as "name invalid", and AutoTest
never clicks through certificate warnings. ``AUTOTEST_TLS_NAME_EXCEPTIONS`` lists such servers exactly
(``host:port``, comma-separated; no wildcards). For a listed server, and only there:

* the certificate must still be genuine: its chain is verified against the trust store (system, certifi,
  ``AUTOTEST_CA_BUNDLE``) and it must be in date. Only the name is not compared;
* the browser is then told to accept **that certificate's public key** (``--ignore-certificate-errors-spki-list``).
  Any other certificate, on that server or anywhere else, is still checked normally, so a different certificate
  appearing at that address (an interception) is refused;
* the infrastructure check reports the exception as a warning, so every report says it was used.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
from urllib.parse import urlsplit

TIMEOUT_S = 8.0
_cache: dict[str, str] = {}


class TlsPinError(Exception):
    pass


def exceptions() -> set[str]:
    out: set[str] = set()
    for part in (os.getenv("AUTOTEST_TLS_NAME_EXCEPTIONS") or "").split(","):
        part = part.strip().lower()
        if not part:
            continue
        if "*" in part or "/" in part or part.count(":") != 1 or not part.split(":")[1].isdigit():
            raise TlsPinError(f"AUTOTEST_TLS_NAME_EXCEPTIONS: {part!r} must be an exact host:port, e.g. 10.0.0.5:8443.")
        out.add(part)
    return out


def _key(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return None
    return f"{parts.hostname.lower()}:{parts.port or 443}"


def listed(url: str) -> bool:
    key = _key(url)
    return bool(key) and key in exceptions()


def verified_certificate(url: str) -> bytes:
    """The server's certificate (DER), after verifying its chain and dates but not its name."""
    from .infra import tls_context  # one trust store for the check and the pin

    parts = urlsplit(url)
    ctx = tls_context()
    ctx.check_hostname = False  # the one thing the exception waives
    ctx.verify_mode = ssl.CERT_REQUIRED
    try:
        with socket.create_connection((parts.hostname, parts.port or 443), TIMEOUT_S) as raw, \
                ctx.wrap_socket(raw) as s:
            return s.getpeercert(binary_form=True)
    except ssl.SSLCertVerificationError as exc:
        raise TlsPinError(f"the certificate of {_key(url)} does not verify even without its name: "
                          f"{exc.verify_message}") from exc
    except (OSError, ssl.SSLError) as exc:
        raise TlsPinError(f"could not read the certificate of {_key(url)}: {exc}") from exc


def spki_pin(der: bytes) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    spki = x509.load_der_x509_certificate(der).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


def pin_for(url: str) -> str | None:
    """The key pin for a listed server (verified once per process), else None."""
    if not listed(url):
        return None
    key = _key(url)
    if key not in _cache:
        _cache[key] = spki_pin(verified_certificate(url))
    return _cache[key]


def launch_args(url: str) -> list[str]:
    """Chromium arguments for exploring/signing in to `url`: empty unless it is a listed server whose certificate
    verified; a listed server whose certificate does not verify gets no exception (the browser refuses it)."""
    try:
        pin = pin_for(url)
    except TlsPinError:
        return []
    return [f"--ignore-certificate-errors-spki-list={pin}"] if pin else []
