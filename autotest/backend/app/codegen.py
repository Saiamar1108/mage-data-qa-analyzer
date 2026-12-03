"""Deterministic Playwright (pytest) code generation from validated structured steps.

The AI never writes code. Every literal is emitted with repr(), and the produced test module is
checked with an AST allowlist before it can be executed.
"""

from __future__ import annotations

import ast
from pathlib import Path

from . import locators
from .models import Screen, TestCase
from .steps import index_elements, validate_case

HELPERS = '''"""Runtime helpers and safety guard for generated tests (do not edit)."""
import os
import re

import pytest
from playwright.sync_api import expect

BASE_ORIGIN = {origin!r}
PAYMENT_HOSTS = re.compile(r"(?i)(^|\\.)(stripe\\.com|paypal\\.com|braintreegateway\\.com|adyen\\.com|"
                           r"checkout\\.com|razorpay\\.com|squareup\\.com|klarna\\.com|authorize\\.net)$")


def goto(page, path):
    response = page.goto(BASE_ORIGIN + path, wait_until="domcontentloaded")
    if response is not None:
        assert response.status < 400, f"{{path}} returned HTTP {{response.status}}"


def secret(name):
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"Credential {{name}} not provided (set it as an environment variable)")
    return value


def expect_validity(locator, valid):
    actual = locator.evaluate("el => el.checkValidity()")
    message = locator.evaluate("el => el.validationMessage")
    state = "valid" if valid else "invalid"
    assert actual is valid, f"Expected field to be {{state}}; browser says: {{message or 'valid'}}"


def expect_path(page, path):
    expect(page).to_have_url(re.compile("^" + re.escape(BASE_ORIGIN + path) + r"([?#].*)?$"))


def expect_text(page, text):
    expect(page.get_by_text(text, exact=False).first).to_be_visible()
'''

CONFTEST = '''"""Browser fixtures: isolated context, safety route guard, logs and screenshots (do not edit)."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from autotest_helpers import BASE_ORIGIN, PAYMENT_HOSTS

ARTIFACTS = Path(os.environ.get("AUTOTEST_ARTIFACTS", "artifacts"))
ALLOW_WRITES = os.environ.get("AUTOTEST_ALLOW_WRITES") == "1"
ACTION_TIMEOUT_MS = int(os.environ.get("AUTOTEST_ACTION_TIMEOUT_MS", "5000"))
NAV_TIMEOUT_MS = int(os.environ.get("AUTOTEST_NAV_TIMEOUT_MS", "15000"))
TRACE = os.environ.get("AUTOTEST_TRACE", "failure")  # failure | always | off


def _origin(url):
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture()
def page(browser, request):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    case_id = request.node.name.replace("test_", "").replace("_", "-")
    log = {"console": [], "page_errors": [], "blocked_requests": [], "failed_requests": []}
    state = os.environ.get("AUTOTEST_STORAGE_STATE")  # saved login session (temp file, removed after run)
    context = browser.new_context(viewport={"width": 1280, "height": 800},
                                  storage_state=state if state and Path(state).exists() else None)

    def guard(route):
        req = route.request
        host = urlsplit(req.url).hostname or ""
        same = _origin(req.url) == BASE_ORIGIN
        if PAYMENT_HOSTS.search(host):
            reason = "payment provider"
        elif req.resource_type == "document" and not same:
            reason = "off-site navigation"
        elif req.method.upper() not in ("GET", "HEAD", "OPTIONS") and not (ALLOW_WRITES and same):
            reason = f"{req.method} request (read-only mode)"
        else:
            return route.continue_()
        log["blocked_requests"].append(f"{req.method} {req.url} - {reason}")
        return route.abort()

    context.route("**/*", guard)
    if TRACE != "off":
        context.tracing.start(screenshots=True, snapshots=True)
    pg = context.new_page()
    pg.set_default_timeout(ACTION_TIMEOUT_MS)
    pg.set_default_navigation_timeout(NAV_TIMEOUT_MS)
    pg.on("console", lambda m: log["console"].append(f"[{m.type}] {m.text}"))
    pg.on("pageerror", lambda e: log["page_errors"].append(str(e)))
    pg.on("requestfailed", lambda r: log["failed_requests"].append(f"{r.method} {r.url}"))
    yield pg
    try:
        pg.screenshot(path=str(ARTIFACTS / f"{case_id}.png"), full_page=True)
    except Exception as exc:  # page may be closed or crashed
        log["page_errors"].append(f"screenshot failed: {exc}")
    log["url"] = pg.url
    (ARTIFACTS / f"{case_id}.json").write_text(json.dumps(log, indent=2))
    if TRACE != "off":
        report = getattr(request.node, "autotest_call_report", None)
        failed = report is None or report.failed
        context.tracing.stop(path=str(ARTIFACTS / f"{case_id}.zip") if failed or TRACE == "always" else None)
    context.close()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        item.autotest_call_report = report  # lets the page fixture keep traces only for failures
'''

ALLOWED_IMPORTS = {"os", "re", "json", "pathlib", "urllib.parse", "pytest", "playwright.sync_api", "autotest_helpers"}
TEST_FILE_IMPORTS = {"playwright.sync_api", "autotest_helpers"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "open", "__import__", "system", "popen", "remove", "rmtree",
                   "unlink", "run", "call", "Popen", "getattr", "setattr", "delattr", "globals", "locals"}


class ScriptValidationError(ValueError):
    pass


def func_name(case_id: str) -> str:
    return "test_" + case_id.replace("-", "_")


def _step_code(step, screens_by_id, elements) -> list[str]:
    a = step.action
    if a == "goto":
        screen = screens_by_id[step.screen_id]
        lines = [f"goto(page, {screen.path!r})"]
        for element_id in screen.entry:  # UI state (tab, menu, modal): replay the trigger clicks
            lines += [f"{locators.render(elements[element_id].locator)}.click()",
                      "page.wait_for_timeout(300)"]
        return lines
    if a == "expect_url":
        return [f"expect_path(page, {screens_by_id[step.screen_id].path!r})"]
    if a == "expect_text":
        return [f"expect_text(page, {step.value!r})"]
    loc = locators.render(elements[step.element_id].locator)
    value = f"secret({step.secret_env!r})" if step.secret_env else repr(step.value or "")
    return {
        "click": [f"{loc}.click()", "page.wait_for_load_state('domcontentloaded')"],
        "fill": [f"{loc}.fill({value})"],
        "select": [f"{loc}.select_option(label={step.value!r})"],
        "check": [f"{loc}.check()"],
        "expect_visible": [f"expect({loc}).to_be_visible()"],
        "expect_invalid": [f"expect_validity({loc}, False)"],
        "expect_valid": [f"expect_validity({loc}, True)"],
    }[a]


def render_tests(cases: list[TestCase], screens: list[Screen]) -> str:
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    lines = [
        '"""Generated by AutoTest from approved, validated test cases. Do not edit by hand."""',
        "from playwright.sync_api import expect",
        "",
        "from autotest_helpers import expect_path, expect_text, expect_validity, goto, secret",
        "",
    ]
    for case in cases:
        issues = validate_case(case, screens)
        if issues:
            raise ScriptValidationError(f"{case.id}: {issues[0]}")
        screen = screens_by_id[case.screen_id]
        doc = (f"{case.id} | {screen.id} {screen.name} | {case.category} | priority={case.priority or '-'}\n"
               f"{case.title}\nExpected: {case.expected_result}")
        lines += ["", "", f"def {func_name(case.id)}(page):", f"    {doc!r}"]
        for n, step in enumerate(case.steps, 1):
            for code in _step_code(step, screens_by_id, elements):
                lines.append(f"    {code}  # step {n}")
    return "\n".join(lines) + "\n"


def validate_script(source: str, filename: str = "<generated>") -> None:
    """AST allowlist: only expected imports, no dangerous builtins, only test_ functions."""
    try:
        tree = ast.parse(source, filename)
        compile(tree, filename, "exec")
    except SyntaxError as exc:
        raise ScriptValidationError(f"{filename}: syntax error at line {exc.lineno}: {exc.msg}") from exc
    allowed = TEST_FILE_IMPORTS if filename.startswith("test_") else ALLOWED_IMPORTS
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name not in allowed]
        elif isinstance(node, ast.ImportFrom):
            bad = [] if node.module in allowed else [node.module or "."]
        else:
            bad = []
        if bad:
            raise ScriptValidationError(f"{filename}: import of {bad} is not allowed")
        if isinstance(node, ast.Call) and filename.startswith("test_"):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name in FORBIDDEN_CALLS:
                raise ScriptValidationError(f"{filename}: call to '{name}' is not allowed (line {node.lineno})")
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Lambda)) and filename.startswith("test_"):
            raise ScriptValidationError(f"{filename}: unexpected construct {type(node).__name__}")
    if filename.startswith("test_"):
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("test_"):
                raise ScriptValidationError(f"{filename}: unexpected function {node.name}")
            if isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef)):
                raise ScriptValidationError(f"{filename}: unexpected {type(node).__name__}")


def build_suite(cases: list[TestCase], screens: list[Screen], origin: str, out_dir: Path) -> Path:
    """Write a self-contained pytest suite for approved cases. Returns the suite directory."""
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "autotest_helpers.py": HELPERS.format(origin=origin),
        "conftest.py": CONFTEST,
        "test_generated.py": render_tests(cases, screens),
        "pytest.ini": "[pytest]\naddopts = -p no:cacheprovider\n",
    }
    for name, source in files.items():
        if name.endswith(".py"):
            validate_script(source, name)
    for name, source in files.items():
        (out_dir / name).write_text(source)
    return out_dir
