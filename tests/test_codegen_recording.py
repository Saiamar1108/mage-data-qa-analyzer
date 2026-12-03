"""Offline Codegen lifecycle and static-safety tests; browsers are never launched."""

from pathlib import Path

import pytest

from src.qa_analyst.automation.codegen_validation import validate_codegen_draft
from src.qa_analyst.automation.configuration_models import (
    AllowedHost,
    AutomationConfiguration,
    EnvironmentProfile,
)
from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.ai.review_store import ReviewStore
from src.qa_analyst.ui import codegen_controller
from src.qa_analyst.ui.codegen_controller import (
    CODEGEN_RECORDING,
    CodegenError,
    RecordingStatus,
    codegen_approval_is_current,
    discard_codegen_recording,
    start_codegen_recording,
    validate_codegen_target,
)
from src.qa_analyst.generation.standardizer import standardize_test_cases


SAFE_CODE = '''from playwright.sync_api import Playwright, sync_playwright

def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("http://localhost:8501")
    page.get_by_role("button", name="Continue").click()
    context.close()
    browser.close()

with sync_playwright() as playwright:
    run(playwright)
'''


def _approved_review_queue(tmp_path):
    from tests.test_ui_single_page_workspace import _state_for_upload
    from src.qa_analyst.ui.session_state import UPLOAD_VALIDATION

    state, _ = _state_for_upload()
    imported = state[UPLOAD_VALIDATION].validation.cases
    standardized = standardize_test_cases(imported)
    queue = ReviewQueueService(ReviewStore(tmp_path / "codegen-review.sqlite"))
    queue.register_all(standardized_cases=standardized, source_cases=imported)
    item = next(
        item for item in queue.list_queue()
        if item.source_references[0].original_row_number == standardized[0].excel_row_number
    )
    queue.approve(item.review_item_id)
    case = next(case for case in standardized if case.excel_row_number == item.source_references[0].original_row_number)
    return queue, SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)


def test_codegen_draft_accepts_supported_actions_and_target_origin():
    result = validate_codegen_draft(SAFE_CODE, "http://localhost:8501")

    assert result.is_valid
    assert result.issues == ()


@pytest.mark.parametrize("source", (
    SAFE_CODE.replace('page.goto("http://localhost:8501")', 'page.goto("https://attacker.invalid")'),
    SAFE_CODE.replace('page.goto("http://localhost:8501")', 'page.goto("//attacker.invalid")'),
    SAFE_CODE.replace('page.goto("http://localhost:8501")', 'page.goto("https:attacker.invalid")'),
    SAFE_CODE.replace('page.goto("http://localhost:8501")', 'page.goto("http://user@localhost:8501")'),
    SAFE_CODE.replace('page.get_by_role("button", name="Continue").click()', 'eval("__import__(\'os\').system(\'open\')")'),
    SAFE_CODE.replace('from playwright.sync_api import Playwright, sync_playwright', 'import subprocess'),
))
def test_codegen_static_validation_rejects_other_hosts_and_unsafe_constructs(source):
    result = validate_codegen_draft(source, "http://localhost:8501")

    assert not result.is_valid
    assert result.issues


def test_codegen_static_validation_rejects_password_field_fills():
    source = SAFE_CODE.replace(
        'page.get_by_role("button", name="Continue").click()',
        'page.get_by_label("Password").fill("synthetic-placeholder")',
    )

    result = validate_codegen_draft(source, "http://localhost:8501")

    assert not result.is_valid
    assert any("credential-like field" in issue for issue in result.issues)


def test_production_marked_target_is_blocked_and_external_target_needs_consent():
    with pytest.raises(CodegenError, match="production-marked"):
        validate_codegen_target("https://qa-production.example.test", authorized_nonproduction=True)

    with pytest.raises(CodegenError, match="Confirm"):
        validate_codegen_target("https://qa.example.org", authorized_nonproduction=False)

    assert validate_codegen_target("https://qa.example.org", authorized_nonproduction=True) == (
        "https", "qa.example.org", 443,
    )


def test_configured_codegen_target_must_match_exact_host_policy():
    profile = EnvironmentProfile(
        "test", "QA", "QA_BASE_URL", (AllowedHost("qa.example.test", 443),),
    )
    config = AutomationConfiguration(environments=(profile,))

    assert validate_codegen_target(
        "https://qa.example.test", authorized_nonproduction=True,
        configuration=config, environment_id="test",
    ) == ("https", "qa.example.test", 443)
    with pytest.raises(CodegenError, match="host policy"):
        validate_codegen_target(
            "https://qa.example.test.attacker.invalid", authorized_nonproduction=True,
            configuration=config, environment_id="test",
        )


def test_codegen_start_uses_argument_list_and_creates_source_bound_recording(monkeypatch, tmp_path):
    monkeypatch.setattr(codegen_controller.importlib.util, "find_spec", lambda _name: object())
    calls = []
    review_queue, identity = _approved_review_queue(tmp_path)

    class FakeProcess:
        pid = 4321

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeProcess()

    state = {}
    draft = start_codegen_recording(
        state,
        url="http://localhost:8080",
        source_identity=identity,
        source_fingerprint="source-hash",
        authorized_nonproduction=False,
        review_queue=review_queue,
        popen_factory=fake_popen,
    )

    command, kwargs = calls[0]
    assert draft.status is RecordingStatus.RECORDING
    assert draft.source_identity == identity
    assert draft.source_fingerprint == "source-hash"
    assert command[:5] == [command[0], "-m", "playwright", "codegen", "--target=python"]
    assert command[-1] == "http://localhost:8080"
    assert kwargs["shell"] is False
    assert kwargs["start_new_session"] is True
    assert draft.url_fingerprint not in " ".join(command)

    discard_codegen_recording(state)
    assert CODEGEN_RECORDING not in state


def test_missing_playwright_dependency_fails_without_launching(monkeypatch, tmp_path):
    monkeypatch.setattr(codegen_controller.importlib.util, "find_spec", lambda _name: None)
    review_queue, identity = _approved_review_queue(tmp_path)
    state = {}
    draft = start_codegen_recording(
        state,
        url="http://localhost:8080",
        source_identity=identity,
        source_fingerprint="source-hash",
        authorized_nonproduction=False,
        review_queue=review_queue,
        popen_factory=lambda *_args, **_kwargs: pytest.fail("must not start process"),
    )

    assert draft.status is RecordingStatus.UNAVAILABLE
    assert "not installed" in draft.message


def test_completed_codegen_output_is_captured_and_validated_without_execution(monkeypatch, tmp_path):
    monkeypatch.setattr(codegen_controller.importlib.util, "find_spec", lambda _name: object())
    review_queue, identity = _approved_review_queue(tmp_path)

    class FinishedProcess:
        pid = 54321

        def poll(self):
            return 0

    def fake_popen(command, **_kwargs):
        output_path = next(Path(part.split("=", 1)[1]) for part in command if part.startswith("--output="))
        output_path.write_text(SAFE_CODE, encoding="utf-8")
        return FinishedProcess()

    state = {}
    started = start_codegen_recording(
        state,
        url="http://localhost:8501",
        source_identity=identity,
        source_fingerprint="fingerprint",
        authorized_nonproduction=False,
        review_queue=review_queue,
        popen_factory=fake_popen,
    )
    completed = codegen_controller.refresh_codegen_recording(state)

    assert started.status is RecordingStatus.RECORDING
    assert completed is not None
    assert completed.status is RecordingStatus.DRAFT_READY
    assert completed.source_identity == identity
    assert completed.validation is not None and completed.validation.is_valid
    assert completed.code == SAFE_CODE


def test_session_upload_clear_terminates_and_discards_active_codegen(monkeypatch, tmp_path):
    from src.qa_analyst.ui.session_state import clear_analysis_state

    monkeypatch.setattr(codegen_controller.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(codegen_controller.os, "killpg", lambda *_args: (_ for _ in ()).throw(ProcessLookupError()))
    review_queue, identity = _approved_review_queue(tmp_path)

    class RunningProcess:
        pid = 987654
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    process = RunningProcess()
    state = {}
    draft = start_codegen_recording(
        state,
        url="http://localhost:8501",
        source_identity=identity,
        source_fingerprint="fingerprint",
        authorized_nonproduction=False,
        review_queue=review_queue,
        popen_factory=lambda *_args, **_kwargs: process,
    )
    assert draft.recording_id in codegen_controller._RUNNING

    clear_analysis_state(state)

    assert process.terminated is True
    assert CODEGEN_RECORDING not in state
    assert draft.recording_id not in codegen_controller._RUNNING


def test_revoked_approval_invalidates_codegen_recording(monkeypatch, tmp_path):
    monkeypatch.setattr(codegen_controller.importlib.util, "find_spec", lambda _name: object())
    review_queue, identity = _approved_review_queue(tmp_path)

    class RunningProcess:
        pid = 987655

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    state = {}
    draft = start_codegen_recording(
        state,
        url="http://localhost:8501",
        source_identity=identity,
        source_fingerprint="fingerprint",
        authorized_nonproduction=False,
        review_queue=review_queue,
        popen_factory=lambda *_args, **_kwargs: RunningProcess(),
    )
    assert codegen_approval_is_current(draft, review_queue)
    item = next(item for item in review_queue.list_queue() if item.source_references[0].original_row_number == identity.excel_row_number)
    review_queue.request_clarification(item.review_item_id, "Recheck before generating code")

    assert not codegen_approval_is_current(draft, review_queue)
    discard_codegen_recording(state)


_CODEGEN_TEMPLATE = '''import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("http://localhost:8000/login")
    {line}

    # ---------------------
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
'''


@pytest.mark.parametrize("line", [
    'page.get_by_role("row").first.click()',
    'page.get_by_role("row").nth(1).click()',
    'page.get_by_role("cell").filter(has_text="x").click()',
    'page.locator("div").filter(has_text=re.compile(r"^Hi$")).click()',
    'page.locator("iframe").content_frame.get_by_role("button").click()',
    'page.get_by_role("dialog").get_by_text("OK").click()',
    'page.get_by_title("Help").click()',
    'page.get_by_alt_text("Logo").dblclick()',
    'page.get_by_role("link").click(button="right")',
    'expect(page.get_by_role("checkbox")).to_be_checked()',
])
def test_common_codegen_locator_chains_are_accepted(line):
    from src.qa_analyst.automation.codegen_validation import validate_codegen_draft
    result = validate_codegen_draft(_CODEGEN_TEMPLATE.format(line=line), "http://localhost:8000/")
    assert result.is_valid, result.issues


@pytest.mark.parametrize("line", [
    'page.first.click()',
    'page.nth(0).click()',
    'page.get_by_role("row").nth("1").click()',
    'page.get_by_role("row").filter(has=page.locator("x")).click()',
    'page.get_by_role("row").evaluate("document.cookie")',
    'page.get_by_role("row").click(button=__import__("os"))',
    'page.get_by_role("row").first.fill("x").click()',
    'page.get_by_label("Password").first.fill("secret")',
])
def test_unsafe_or_unknown_codegen_chains_are_rejected(line):
    from src.qa_analyst.automation.codegen_validation import validate_codegen_draft
    result = validate_codegen_draft(_CODEGEN_TEMPLATE.format(line=line), "http://localhost:8000/")
    assert not result.is_valid
