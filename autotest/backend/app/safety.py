"""Safety policy shared by exploration, test validation and execution.

Rules (prototype level, deliberately conservative):
* Only http(s) targets without embedded credentials.
* Hosts labelled ``prod``/``production`` are refused.
* Local/test hosts are allowed; any other host needs an explicit authorization attestation.
* Exploration is read-only: only GET navigations, no form submission, and links to
  state-changing URLs (``/cart/change?...``, ``/logout``) are never followed.
* Execution is read-only by default. In *approved write mode* the operator lists same-origin
  path patterns (the write scope, e.g. ``/cart/*``) where state-changing requests are allowed.
* Destructive-action protection always applies, also inside the write scope: elements whose text
  looks destructive (delete, pay, checkout, log out ...) are never clicked, and requests to payment
  providers or hard-blocked paths (checkout, payment, delete, logout) are aborted.
* Bot challenges (CAPTCHA, "verify you are human") are detected and reported as blocked;
  they are never bypassed.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

LOCAL_SUFFIXES = (".localhost", ".test")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# Never clicked, in any mode.
DESTRUCTIVE_PATTERN = re.compile(
    r"(?i)\b(delete|destroy|erase|purge|drop|deactivate|terminate|close\s+account|"
    r"remove\s+(?:my\s+)?(?:account|user|profile|all)|"
    r"unsubscribe|cancel\s+(?:subscription|order|plan)|pay|payment|purchase|buy|place\s+order|"
    r"confirm\s+order|submit\s+order|checkout|check\s+out|transfer|send\s+money|wire|donate|"
    r"log\s*out|sign\s*out|reset\s+(?:all|account|data))\b"
)
# Reversible state changes (cart item removal, clearing a list): allowed only in approved write mode.
SOFT_WRITE_PATTERN = re.compile(r"(?i)^\s*(?:remove|clear|empty\s+cart|update(?:\s+cart)?|x|×|✕)\s*$|\bremove\b")
# URLs whose GET has side effects (or ends a session). Exploration never follows them.
STATE_CHANGING_URL = re.compile(
    r"(?i)/(?:log-?out|sign-?out|logoff|delete|destroy|remove|unsubscribe|cancel|clear|change|update|add)"
    r"(?:\.[a-z0-9]+)?(?:[/?#]|$)"
)
# Requests that are never allowed, even inside an approved write scope.
HARD_BLOCKED_PATH = re.compile(
    r"(?i)/(?:checkouts?|payments?|pay|purchase|orders?/[^/]+/(?:cancel|delete)|delete|destroy|"
    r"log-?out|sign-?out|account/(?:delete|close|deactivate))(?:[/.?#]|$)"
)
# Analytics/telemetry beacons. Blocking them never affects what a test verifies.
_DEFAULT_TELEMETRY = (
    r"google-analytics\.com|googletagmanager\.com|doubleclick\.net|facebook\.(?:com|net)/tr|"
    r"hotjar\.|segment\.(?:io|com)|sentry\.io|newrelic\.com|nr-data\.net|clarity\.ms|"
    r"/(?:collect|analytics|telemetry|metrics|beacon|track|tracking|pixel|rum|events?|logs?)(?:[/?]|$)|"
    r"monorail|otlp|produce_batch|"
    # Cloudflare edge endpoints (RUM beacon, passive bot-detection script): the CDN, never the application.
    # Still blocked; only not mistaken for an application write. Interactive challenges are detected separately.
    r"/cdn-cgi/"
)
TELEMETRY_PATTERN = re.compile("(?i)(" + os.getenv("AUTOTEST_TELEMETRY_PATTERNS", _DEFAULT_TELEMETRY) + ")")

# Bot-protection pages. AutoTest stops and reports "blocked"; it never tries to solve them.
BOT_CHALLENGE_TEXT = re.compile(
    r"(?i)(verify you are human|verify you are a human|your connection needs to be verified|"
    r"checking your browser|are you a robot|complete the captcha|unusual traffic|"
    r"attention required!? \| cloudflare|just a moment\.\.\.)"
)
BOT_CHALLENGE_JS = """() => {
  const sel = 'iframe[src*="challenges.cloudflare.com"], iframe[src*="hcaptcha.com"], iframe[src*="recaptcha"],'
            + ' #challenge-form, #cf-challenge-running, .cf-turnstile, .g-recaptcha, .h-captcha';
  const text = ((document.title || '') + ' ' + (document.body ? document.body.innerText.slice(0, 2000) : ''));
  return {selector: !!document.querySelector(sel), text};
}"""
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
    from .egress import check_target_host  # local import: egress imports nothing from here

    refused = check_target_host(host)
    if refused:
        raise UnsafeTargetError(f"{refused} AutoTest does not test internal or link-local addresses "
                                "(SSRF protection). To test a private-network staging host, add its range to "
                                "AUTOTEST_ALLOWED_PRIVATE_NETS.")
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


def is_soft_write_text(*texts: str | None) -> bool:
    return any(t and SOFT_WRITE_PATTERN.search(t) for t in texts)


_STATE_CHANGING_QUERY = re.compile(r"(?i)(?:^|&)(?:log-?out|sign-?out|delete|remove|clear|unsubscribe)(?:=|&|$)|"
                                   r"(?:^|&)action=(?:delete|remove|logout|cancel|clear)\b|(?:^|&)quantity=0(?:&|$)")
# Link labels whose target is never visited, even when the URL itself looks harmless.
_NEVER_VISIT_LABEL = re.compile(r"(?i)\b(log\s*out|sign\s*out|delete|remove|cancel|unsubscribe|deactivate|"
                                r"terminate|close\s+account|erase|destroy)\b")


def is_state_changing_url(url: str | None) -> bool:
    if not url:
        return False
    parts = urlsplit(url)
    return bool(STATE_CHANGING_URL.search(parts.path or "/") or _STATE_CHANGING_QUERY.search(parts.query or ""))


def may_visit_link(label: str | None, url: str | None) -> bool:
    """Can exploration open this link's URL with a GET? (Clicking destructive elements stays forbidden.)

    A "Check Out" link to /cart is visited; logout, delete and state-changing URLs never are.
    """
    if not url or is_state_changing_url(url) or is_hard_blocked_url(url):
        return False
    return not (label and _NEVER_VISIT_LABEL.search(label))


def is_hard_blocked_url(url: str) -> bool:
    return is_payment_url(url) or bool(HARD_BLOCKED_PATH.search(urlsplit(url).path or "/"))


def is_telemetry_url(url: str) -> bool:
    return bool(TELEMETRY_PATTERN.search(url or ""))


def is_bot_challenge(result: dict | None) -> bool:
    """`result` is the value of BOT_CHALLENGE_JS evaluated in the page."""
    if not result:
        return False
    return bool(result.get("selector")) or bool(BOT_CHALLENGE_TEXT.search(result.get("text") or ""))


_SCOPE_PATTERN = re.compile(r"^/[A-Za-z0-9_\-./*{}]*$")


def validate_write_scope(patterns: list[str] | None) -> list[str]:
    """Approved write scope: same-origin path globs like '/cart/*'. Hard-blocked paths are refused."""
    clean: list[str] = []
    for raw in patterns or []:
        pattern = (raw or "").strip()
        if not pattern:
            continue
        if not _SCOPE_PATTERN.match(pattern) or pattern in ("/*", "/**", "*"):
            raise UnsafeTargetError(f"Write scope '{pattern}' must be a specific path pattern such as /cart/*.")
        if HARD_BLOCKED_PATH.search(pattern.replace("*", "x")):
            raise UnsafeTargetError(f"Write scope '{pattern}' covers checkout, payment, deletion or logout; "
                                    "these are always blocked.")
        clean.append(pattern)
    return clean[:20]


def in_write_scope(url: str, origin: str, scope: list[str]) -> bool:
    if not scope or not same_origin(url, origin) or is_hard_blocked_url(url):
        return False
    path = urlsplit(url).path or "/"
    return any(fnmatch.fnmatchcase(path, p) or fnmatch.fnmatchcase(path, p.rstrip("*").rstrip("/") or "/")
               for p in scope)


def is_payment_url(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return bool(PAYMENT_HOST_PATTERN.search(host))


def is_sensitive_input(*texts: str | None) -> bool:
    return any(t and SENSITIVE_INPUT_PATTERN.search(t) for t in texts)


# Methods HTTP defines as safe (read-only). QUERY (draft-ietf-httpbis-safe-method-w-body) is a GET with a body:
# sites use it for product listings and searches, and blocking it hid every product list from exploration.
SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "QUERY")


class ReadPostError(ValueError):
    pass


def read_posts() -> set[str]:
    """Exact same-site paths whose POST requests only read data (AUTOTEST_READ_POSTS, comma separated).

    Some apps fetch lists with POST (the Mage Data app's /mage/License/getAllLicenseList). Read-only mode would
    block them and the page would show no data. Only paths you list, exactly as written, are let through; no
    wildcards, no query strings, and never a checkout/payment/delete/logout path."""
    raw = os.getenv("AUTOTEST_READ_POSTS", "")
    paths = {p.strip() for p in raw.split(",") if p.strip()}
    for p in paths:
        if not p.startswith("/") or any(c in p for c in "*?#[] ") or HARD_BLOCKED_PATH.search(p):
            raise ReadPostError(f"AUTOTEST_READ_POSTS entry {p!r} must be an exact path such as /app/list, without "
                                "wildcards or a query, and never a checkout, payment, delete or logout path")
    return paths


def is_read_post(method: str, url: str, origin: str) -> bool:
    return method.upper() == "POST" and same_origin(url, origin) and (urlsplit(url).path or "/") in read_posts()


def request_decision(method: str, url: str, resource_type: str, origin: str, write_scope: list[str]) -> str | None:
    """Why a request must be aborted, or None to let it through. Shared by exploration and execution."""
    if is_payment_url(url):
        return "payment provider"
    same = same_origin(url, origin)
    if resource_type == "document" and not same:
        return "off-site navigation"
    if same and HARD_BLOCKED_PATH.search(urlsplit(url).path or "/") and (
            resource_type == "document" or method.upper() not in SAFE_METHODS):
        return "destructive-action protection (checkout/payment/delete/logout path)"
    if method.upper() not in SAFE_METHODS:
        if in_write_scope(url, origin, write_scope) or is_read_post(method, url, origin):
            return None
        return f"{method.upper()} request outside the approved write scope" if write_scope else \
            f"{method.upper()} request (read-only mode)"
    return None


def write_route_handler(origin: str, write_scope: list[str]):
    """Playwright route handler. Empty scope = read-only (safe methods only)."""

    def handler(route) -> None:  # pragma: no cover - exercised via explorer integration tests
        request = route.request
        if request_decision(request.method, request.url, request.resource_type, origin, write_scope):
            return route.abort()
        return route.continue_()

    return handler


def read_only_route_handler(origin: str):
    """Exploration: GET only, same-origin documents, no payments or hard-blocked paths."""
    return write_route_handler(origin, [])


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
    # long opaque tokens: must mix digits and letters; '/' is excluded so URL paths survive
    re.compile(r"\b(?=[A-Za-z0-9+_-]{40,})(?=[A-Za-z_+-]*\d)(?=[0-9_+-]*[A-Za-z])[A-Za-z0-9+_-]{40,}={0,2}"),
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
