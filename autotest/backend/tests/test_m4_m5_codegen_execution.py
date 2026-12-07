import pytest

from app.codegen import ScriptValidationError, build_suite, render_tests, validate_script
from app.executor import execute
from app.explorer import explore
from app.generator import generate
from app.models import ReviewStatus
from app.reporter import summarize, write_html
from app.safety import validate_target


def test_validator_blocks_dangerous_code():
    for bad in ["import subprocess\n", "def test_x(page):\n    eval('1')\n",
                "def helper():\n    pass\n", "from os import system\n", "def test_x(page)\n"]:
        with pytest.raises(ScriptValidationError):
            validate_script(bad, "test_generated.py")


@pytest.fixture(scope="module")
def explored(demo_url, tmp_path_factory):
    target = validate_target(demo_url, authorized=False)
    out = tmp_path_factory.mktemp("run")
    screens = explore(target.url, target.origin, out / "screens", max_screens=15)
    screens, cases, warnings = generate(screens, designer=None)
    return target, out, screens, cases


def test_render_escapes_values(explored):
    target, out, screens, cases = explored
    case = cases[0].model_copy(update={"title": 'evil """ title\nimport os'})
    source = render_tests([case], screens)
    validate_script(source, "test_generated.py")
    assert "import os" not in source.split("\n")[3:][0]


def test_end_to_end_execution_on_demo_site(explored, monkeypatch):
    target, out, screens, cases = explored
    monkeypatch.delenv("AUTOTEST_PASSWORD", raising=False)
    for c in cases:
        c.status = ReviewStatus.APPROVED
    suite = build_suite(cases, screens, target.origin, out / "tests")
    results, output = execute(suite, cases, timeout_s=240, origin=target.origin)
    by_id = {r.test_case_id: r for r in results}
    outcomes = {r.outcome for r in results}
    assert "error" not in outcomes, output[-3000:]

    by_title = {c.title: by_id[c.id] for c in cases}
    assert by_title["/careers.html loads without an error"].outcome == "failed"
    assert "404" in by_title["/careers.html loads without an error"].message
    assert by_title["Email rejects a malformed email"].outcome == "passed"
    # read-only execution: cases that write are reported blocked, never passed
    add = by_title["'Add to cart' increases 'Cart' by 1"]
    assert add.outcome == "blocked"
    assert all(r.screenshot for r in results if r.outcome not in ("skipped", "blocked"))

    summary = summarize(screens, cases, results)
    assert summary["total"] == len(cases) and summary["failed"] == 2
    assert summary["blocked"] == sum(c.requires_writes for c in cases) > 0
    assert 0 < summary["pass_rate"] < 100 and summary["pass_rate_all"] < summary["pass_rate"]
    write_html(out / "report.html", {"id": 1, "url": target.url, "ai_mode": "heuristic"}, summary,
               screens, cases, results)
    assert "Screen coverage" in (out / "report.html").read_text()
