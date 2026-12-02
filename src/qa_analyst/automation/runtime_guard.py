"""Runtime URL policy shared by offline checks and generated script templates."""

from __future__ import annotations

from urllib.parse import urlsplit


ALLOWED_URL_HELPER_SOURCE = r'''def _allowed_url(url: str) -> bool:
    if ALLOW_PRODUCTION:
        return False
    if not url or "\\" in url or any(character.isspace() or ord(character) < 32 for character in url):
        return False
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not hostname:
        return False
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        return False
    if parsed.netloc.endswith(":"):
        return False
    try:
        normalized = hostname.encode("idna").decode("ascii").casefold().rstrip(".")
    except UnicodeError:
        return False
    if any(label in {"prod", "production"} for label in normalized.split(".")):
        return False
    effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
    for allowed_host, allowed_port in ALLOWED_HOSTS:
        expected_port = allowed_port if allowed_port is not None else (443 if parsed.scheme == "https" else 80)
        if normalized == allowed_host and effective_port == expected_port:
            return True
    return False
'''

VALIDATED_DESTINATION_HELPER_SOURCE = r'''def _validated_destination(base_url: str, route: str) -> str:
    if ALLOW_PRODUCTION:
        raise RuntimeError("Production navigation is disabled")
    if not _allowed_url(base_url):
        raise RuntimeError("Configured base URL is missing, malformed, or not allowlisted")
    if (not route.startswith("/") or route.startswith("//") or "?" in route or "#" in route
            or "\\" in route or any(part == ".." for part in route.split("/"))
            or any(character.isspace() or ord(character) < 32 for character in route)):
        raise RuntimeError("Configured page route is invalid")
    destination = base_url.rstrip("/") + route
    if not _allowed_url(destination):
        raise RuntimeError("Navigation destination is not allowlisted")
    return destination
'''

NAVIGATION_GUARD_HELPER_SOURCE = r'''def _guard_navigation(route: Route) -> None:
    if route.request.resource_type == "document" and not _allowed_url(route.request.url):
        route.abort()
    else:
        route.continue_()
'''

REQUIRED_TEST_DATA_HELPER_SOURCE = r'''def _required_test_data(name: str) -> str:
    value = os.environ.get(name)
    if not isinstance(name, str) or not name or value is None or value == "":
        raise RuntimeError("An approved test-data value is unavailable.")
    return value
'''

PERFORM_VALUE_ACTION_HELPER_SOURCE = r'''def _perform_value_action(locator, action: str, value: str) -> None:
    try:
        if action == "fill":
            locator.fill(value)
        elif action == "select":
            locator.select_option(label=value)
        elif action == "assert_text":
            expect(locator).to_have_text(value)
        elif action == "assert_value":
            expect(locator).to_have_value(value)
        else:
            raise RuntimeError("Unsupported approved value action.")
    except Exception:
        raise RuntimeError("Approved value action failed.") from None
'''



class RuntimeURLValidationError(ValueError):
    """Sanitized failure for an untrusted runtime URL or route."""


def runtime_url_is_allowed(
    url: str,
    allowed_hosts: tuple[tuple[str, int | None], ...],
    *,
    allow_production: bool = False,
) -> bool:
    """Apply the generated script's exact scheme, host, port and URL checks."""
    if allow_production or not isinstance(url, str) or not url or "\\" in url:
        return False
    if any(character.isspace() or ord(character) < 32 for character in url):
        return False
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not hostname:
        return False
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        return False
    if parsed.netloc.endswith(":"):
        return False
    try:
        normalized = hostname.encode("idna").decode("ascii").casefold().rstrip(".")
    except UnicodeError:
        return False
    if any(label in {"prod", "production"} for label in normalized.split(".")):
        return False
    effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
    for allowed_host, allowed_port in allowed_hosts:
        expected_port = allowed_port if allowed_port is not None else (443 if parsed.scheme == "https" else 80)
        if normalized == allowed_host and effective_port == expected_port:
            return True
    return False


def validate_runtime_destination(
    base_url: str,
    route: str,
    allowed_hosts: tuple[tuple[str, int | None], ...],
    *,
    allow_production: bool = False,
) -> str:
    """Validate base and final destination before a browser is instructed to navigate."""
    if allow_production:
        raise RuntimeURLValidationError("Production navigation is disabled.")
    if not runtime_url_is_allowed(base_url, allowed_hosts):
        raise RuntimeURLValidationError("Configured base URL is missing, malformed, or not allowlisted.")
    if (not isinstance(route, str) or not route.startswith("/") or route.startswith("//")
            or "?" in route or "#" in route or "\\" in route
            or any(part == ".." for part in route.split("/"))
            or any(character.isspace() or ord(character) < 32 for character in route)):
        raise RuntimeURLValidationError("Configured page route is invalid.")
    destination = base_url.rstrip("/") + route
    if not runtime_url_is_allowed(destination, allowed_hosts):
        raise RuntimeURLValidationError("Navigation destination is not allowlisted.")
    return destination
