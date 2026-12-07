"""Phase 6: Playwright execution reliability.

Each test runs a real generated conftest (headless Chromium) against the local DemoShop, with small
hand-written test bodies that hang, crash or fail on purpose.
"""

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app import codegen
from app.config import ConfigError, get_settings
from app.executor import execute
from app.models import TestCase


def _case(n: int) -> TestCase:
    return TestCase(id=f"TC-{n:03d}", screen_id="S1", title=f"case {n}", category="functional", steps=[],
                    expected_result="-")


def _suite(tmp_path: Path, demo_url: str, body: str) -> Path:
    suite = codegen.build_suite([], [], "{0.scheme}://{0.netloc}".format(urlsplit(demo_url)), tmp_path / "tests")
    header = "import time\nfrom autotest_helpers import BASE_ORIGIN\n\n"
    (suite / "test_generated.py").write_text(header + body)
    return suite


def _run(suite, n, **kw):
    kw.setdefault("timeout_s", 120)
    kw.setdefault("max_retries", 0)
    results, output = execute(suite, [_case(i) for i in range(1, n + 1)], **kw)
    return {r.test_case_id: r for r in results}, output


PASSES = '''
def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/index.html")
    assert page.title()
'''


def test_a_killed_re_execution_never_reports_the_previous_pass(tmp_path, demo_url):
    """Regression: the second execution was killed before pytest wrote its JUnit file, and the executor read
    the first execution's JUnit file, so a hung test was reported as passed."""
    suite = _suite(tmp_path, demo_url, PASSES)
    first, _ = _run(suite, 1)
    assert first["TC-001"].outcome == "passed", first["TC-001"].message
    (suite / "test_generated.py").write_text("import time\n\ndef test_TC_001(page):\n    time.sleep(120)\n")
    second, output = _run(suite, 1, timeout_s=8)
    r = second["TC-001"]
    assert r.outcome == "error" and r.failure_kind == "not_run" and "Nothing was verified" in r.message
    assert r.screenshot is None  # the first execution's evidence was removed, not shown as this run's
    assert "timed out" in output


def test_a_hung_test_times_out_alone_and_the_next_test_still_runs(tmp_path, demo_url):
    body = '''
def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/index.html")
    page.wait_for_timeout(60_000)  # hangs inside a Playwright call


def test_TC_002(page):
    page.goto(BASE_ORIGIN + "/index.html")
    assert page.title()
'''
    suite = _suite(tmp_path, demo_url, body)
    res, _ = _run(suite, 2, extra_env={"AUTOTEST_TEST_TIMEOUT_S": "6"})
    assert res["TC-001"].outcome == "failed" and res["TC-001"].failure_kind == "test_timeout", res["TC-001"]
    assert res["TC-002"].outcome == "passed", res["TC-002"].message
    env = json.loads((suite / "environment.json").read_text())
    assert env["browser_launches"] == 2  # relaunched after the timeout rather than reusing a stuck browser


def test_suite_timeout_keeps_finished_results_and_marks_the_rest_not_run(tmp_path, demo_url):
    body = PASSES + '''

def test_TC_002(page):
    time.sleep(120)


def test_TC_003(page):
    page.goto(BASE_ORIGIN + "/index.html")
'''
    suite = _suite(tmp_path, demo_url, body)
    res, _ = _run(suite, 3, timeout_s=15)
    assert res["TC-001"].outcome == "passed"  # finished before the limit: kept from the incremental results
    for cid in ("TC-002", "TC-003"):
        assert res[cid].outcome == "error" and res[cid].failure_kind == "not_run", res[cid]


def test_browser_crash_and_disconnect_fail_that_test_and_the_next_gets_a_new_browser(tmp_path, demo_url):
    body = '''
def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/index.html")
    page.context.new_cdp_session(page).send("Page.crash")


def test_TC_002(page):
    page.goto(BASE_ORIGIN + "/index.html")
    assert page.title()


def test_TC_003(page):
    page.goto(BASE_ORIGIN + "/index.html")
    page.context.browser.close()
    page.goto(BASE_ORIGIN + "/products.html")


def test_TC_004(page):
    page.goto(BASE_ORIGIN + "/products.html")
    assert page.title()
'''
    suite = _suite(tmp_path, demo_url, body)
    res, _ = _run(suite, 4)
    assert res["TC-001"].outcome in ("failed", "error") and res["TC-001"].failure_kind == "browser_crash", res["TC-001"]
    assert res["TC-003"].outcome in ("failed", "error") and res["TC-003"].failure_kind == "browser_crash", res["TC-003"]
    assert res["TC-002"].outcome == "passed" and res["TC-004"].outcome == "passed"
    assert json.loads((suite / "environment.json").read_text())["browser_launches"] >= 2


def test_failure_keeps_dom_screenshot_and_environment(tmp_path, demo_url):
    body = '''
def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/index.html")
    assert page.locator("text=This text is not on the page").count() == 1
'''
    suite = _suite(tmp_path, demo_url, body)
    res, _ = _run(suite, 1)
    r = res["TC-001"]
    assert r.outcome == "failed" and r.dom and r.screenshot
    dom = (suite.parent / r.dom).read_text()
    assert "<html" in dom.lower()
    env = json.loads((suite / "environment.json").read_text())
    assert env["browser"] == "chromium" and env["version"][0].isdigit()
    assert env["viewport"] == {"width": 1280, "height": 800} and env["timezone_id"] == "UTC"


def test_context_settings_reach_the_browser(tmp_path, demo_url, monkeypatch):
    monkeypatch.setenv("AUTOTEST_VIEWPORT", "1024x700")
    monkeypatch.setenv("AUTOTEST_LOCALE", "fr-FR")
    monkeypatch.setenv("AUTOTEST_TIMEZONE", "Asia/Tokyo")
    settings = get_settings()
    body = '''
def test_TC_001(page):
    page.goto(BASE_ORIGIN + "/index.html")
    assert page.evaluate("[innerWidth, innerHeight]") == [1024, 700]
    assert page.evaluate("navigator.language") == "fr-FR"
    assert page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone") == "Asia/Tokyo"
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
'''
    suite = _suite(tmp_path, demo_url, body)
    res, _ = _run(suite, 1, extra_env=settings.browser_env())
    assert res["TC-001"].outcome == "passed", res["TC-001"].message
    assert settings.context_options()["timezone_id"] == "Asia/Tokyo"


@pytest.mark.parametrize("name,value", [("AUTOTEST_BROWSER", "firefox"), ("AUTOTEST_VIEWPORT", "big"),
                                        ("AUTOTEST_LOCALE", "english"), ("AUTOTEST_TIMEZONE", "UTC; rm"),
                                        ("AUTOTEST_TEST_TIMEOUT_S", "1")])
def test_invalid_browser_settings_are_refused_at_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        get_settings()
