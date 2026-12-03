from app.codegen import build_suite
from app.executor import execute, is_transient
from app.models import TestCase, TestStep
from app.reporter import summarize


def _case(case_id, screen_id="S01", steps=None):
    return TestCase(id=case_id, screen_id=screen_id, title=case_id, category="positive", expected_result="x",
                    steps=steps or [TestStep(action="goto", screen_id=screen_id)])


def test_transient_classification():
    assert is_transient("TimeoutError: Locator.click: Timeout 5000ms exceeded")
    assert is_transient("Error: page.goto: net::ERR_CONNECTION_RESET")
    assert is_transient("AssertionError: /x returned HTTP 503")
    assert not is_transient("AssertionError: /careers.html returned HTTP 404")
    assert not is_transient("AssertionError: Expected field to be invalid; browser says: valid")
    assert not is_transient("Error: strict mode violation: resolved to 2 elements")


def test_retry_marks_flaky_and_keeps_every_attempt(tmp_path):
    """A hand-written suite: TC-001 times out once then passes; TC-002 always fails an assertion."""
    suite = tmp_path / "tests"
    suite.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\naddopts = -p no:cacheprovider\n")
    (suite / "test_generated.py").write_text(
        "import os, pathlib\n"
        "MARK = pathlib.Path(__file__).parent / 'seen'\n"
        "def test_TC_001():\n"
        "    if not MARK.exists():\n"
        "        MARK.write_text('1')\n"
        "        raise TimeoutError('Locator.click: Timeout 5000ms exceeded')\n"
        "def test_TC_002():\n"
        "    assert False, 'Expected field to be invalid'\n"
        "def test_TC_003():\n"
        "    pass\n")
    cases = [_case("TC-001"), _case("TC-002"), _case("TC-003")]
    results, output = execute(suite, cases, max_retries=1)
    r = {x.test_case_id: x for x in results}
    assert r["TC-001"].outcome == "passed" and r["TC-001"].flaky and r["TC-001"].attempts == 2
    assert [h["outcome"] for h in r["TC-001"].history] == ["failed", "passed"]
    assert "Timeout" in r["TC-001"].message
    assert r["TC-002"].outcome == "failed" and r["TC-002"].attempts == 1 and not r["TC-002"].flaky
    assert r["TC-003"].attempts == 1
    assert "attempt 2 (retrying 1 transient failures)" in output
    assert (suite / "junit-attempt-1.xml").exists() and (suite / "junit-attempt-2.xml").exists()
    summary = summarize([], cases, results)
    assert summary["flaky"] == 1 and summary["flaky_cases"] == ["TC-001"]
    assert summary["pass_rate"] == 66.7 and summary["stable_pass_rate"] == 33.3


def test_failed_browser_test_keeps_trace_and_screenshot(demo_url, tmp_path):
    from app.explorer import explore
    from app.safety import validate_target
    target = validate_target(demo_url, authorized=False)
    screens = explore(target.url, target.origin, tmp_path / "s", max_screens=12, interact=False)
    broken = next(s for s in screens if s.path == "/careers.html")
    ok = screens[0]
    cases = [_case("TC-001", broken.id), _case("TC-002", ok.id)]
    suite = build_suite(cases, screens, target.origin, tmp_path / "tests")
    results, _ = execute(suite, cases)
    bad, good = results
    assert bad.outcome == "failed" and bad.attempts == 1  # 404 is not transient: no retry
    assert bad.trace and (tmp_path / bad.trace).exists() and (tmp_path / bad.screenshot).exists()
    assert good.outcome == "passed" and good.trace is None and good.screenshot
