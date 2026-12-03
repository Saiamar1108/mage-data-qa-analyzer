"""Safety policy shared by exploration, test validation and execution.

Rules (prototype level, deliberately conservative):
* Only http(s) targets without embedded credentials.
* Hosts labelled ``prod``/``production`` are refused.
* Local/test hosts are allowed; any other host needs an explicit authorization attestation.
* Exploration is read-only: only GET navigations, no clicks, no form submission.
* Elements whose text looks destructive or payment-related are never clicked.
* Requests to known payment providers are always blocked.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

LOCAL_SUFFIXES = (".localhost", ".test")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

DESTRUCTIVE_PATTERN = re.compile(
    r"(?i)\b(delete|remove|destroy|erase|purge|drop|deactivate|terminate|close\s+account|"
    r"unsubscribe|cancel\s+(?:subscription|order|plan)|pay|payment|purchase|buy|place\s+order|"
    r"confirm\s+order|submit\s+order|checkout|check\s+out|transfer|send\s+money|wire|donate|"
    r"log\s*out|sign\s*out|reset\s+(?:all|account|data))\b"
)
PAYMENT_HOST_PATTERN = re.compile(
    r"(?i)(^|\.)(stripe\.com|paypal\.com|braintreegateway\.com|adyen\.com|checkout\.com|"
    r"razorpay\.com|squareup\.com|klarna\.com|authorize\.net)$"
)
SENSITIVE_INPUT_PATTERN = re.compile(r"(?i)(password|passcode|otp|one.?time|pin\b|cvv|cvc|card.?number|ssn|secret|token)")


class UnsafeTargetError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    url: str
    origin: str
    host: str
    is_local: bool


def is_local_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host in LOCAL_HOSTS or host.endswith(LOCAL_SUFFIXES):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_target(url: str, authorized: bool) -> Target:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeTargetError("URL must start with http:// or https:// and include a host.")
    if parts.username or parts.password:
        raise UnsafeTargetError("URLs with embedded credentials are not allowed.")
    host = parts.hostname.lower().rstrip(".")
    if any(label in {"prod", "production"} for label in host.split(".")):
        raise UnsafeTargetError("Production-labelled hosts are blocked. Use a staging or local environment.")
    local = is_local_host(host)
    if not local and not authorized:
        raise UnsafeTargetError(
            "Non-local targets require confirmation that you are authorized to test this website."
        )
    origin = urlunsplit((parts.scheme, parts.netloc.lower(), "", "", ""))
    clean = urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))
    return Target(url=clean, origin=origin, host=host, is_local=local)


def same_origin(url: str, origin: str) -> bool:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.lower(), "", "", "")) == origin


def is_destructive_text(*texts: str | None) -> bool:
    return any(t and DESTRUCTIVE_PATTERN.search(t) for t in texts)


def is_payment_url(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return bool(PAYMENT_HOST_PATTERN.search(host))


def is_sensitive_input(*texts: str | None) -> bool:
    return any(t and SENSITIVE_INPUT_PATTERN.search(t) for t in texts)


def read_only_route_handler(origin: str):
    """Playwright route handler for exploration: GET only, same-origin documents, no payments."""

    def handler(route) -> None:  # pragma: no cover - exercised via explorer integration test
        request = route.request
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            return route.abort()
        if is_payment_url(request.url):
            return route.abort()
        if request.resource_type == "document" and not same_origin(request.url, origin):
            return route.abort()
        return route.continue_()

    return handler


# ---- redaction ---------------------------------------------------------------
# Anything that leaves the browser (Gemini prompts, stored snapshots, logs, UI) passes through
# redact(). Input values are dropped entirely; token-like strings are masked.
_TEXTBOX_VALUE = re.compile(r"^(\s*-\s*(?:textbox|searchbox|combobox|spinbutton)\b[^\n:]*):[^\n]*$", re.M)
_TOKEN_PATTERNS = [
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),  # JWT
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|session(?:id)?|sid|auth|otp|code)"
               r"(\s*[=:]\s*)[^\s&\"',;]+"),
    re.compile(r"\b[A-Fa-f0-9]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
]


def redact(text: str | None) -> str:
    if not text:
        return ""
    text = _TEXTBOX_VALUE.sub(r"\1", text)
    for pattern in _TOKEN_PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text
