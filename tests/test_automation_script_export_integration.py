"""End-to-end offline integration from approved Excel cases to script export."""

from copy import deepcopy

from openpyxl import Workbook

from src.qa_analyst.ai.review_store import ReviewStore
from src.qa_analyst.automation import (
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
    assess_automation_readiness,
    build_readiness_contexts,
    export_validated_scripts,
    generate_playwright_scripts,
    plan_automation_actions,
    validate_playwright_script,
)
from src.qa_analyst.generation.review_queue import ReviewQueueService
from src.qa_analyst.generation.standardizer import standardize_test_cases
from src.qa_analyst.ingestion.data_validator import validate_workbook
from src.qa_analyst.ingestion.excel_reader import read_source_file
from tests.test_automation_action_planner import BASE_URL, _configuration


def test_approved_synthetic_workbook_reaches_validated_script_export(tmp_path):
    source_path = tmp_path / "saucedemo_synthetic.xlsx"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Synthetic Login"
    worksheet.append((
        "Test Case ID", "Module", "Screen Name", "Test Scenario", "Preconditions",
        "Test Steps", "Expected Result", "Priority",
    ))
    worksheet.append((
        "DUPLICATE-ID", "SauceDemo Synthetic", "Login",
        "Click the login button on the synthetic SauceDemo screen",
        "No additional setup is required for this synthetic case",
        "1. Open the synthetic SauceDemo login page\n2. Click the synthetic login button",
        "The synthetic products screen is displayed", "P1",
    ))
    worksheet.append((
        "DUPLICATE-ID", "SauceDemo Synthetic", "Login",
        "Confirm login button interaction remains source traceable",
        "No additional setup is required for this synthetic case",
        "1. Open the synthetic SauceDemo login page\n2. Click the synthetic login button",
        "The synthetic products screen is displayed", "P2",
    ))
    workbook.save(source_path)
    workbook.close()
    source_bytes = source_path.read_bytes()

    imported = validate_workbook(read_source_file(source_path))
    assert len(imported.cases) == 2
    assert [case.source_row_number for case in imported.cases] == [2, 3]
    standardized = standardize_test_cases(imported.cases)
    source_values_before = [deepcopy(case.original_data) for case in standardized]

    review_queue = ReviewQueueService(ReviewStore(tmp_path / "review.sqlite"))
    queue_items = [review_queue.add_standardized_case(case) for case in standardized]
    for item in queue_items:
        review_queue.approve(item.review_item_id, reviewer="synthetic-reviewer")
    events_before = {
        item.review_item_id: review_queue.events(item.review_item_id) for item in queue_items
    }
    config = _configuration()
    source_ids = {
        SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        for case in standardized
    }
    page_map = {identity: "synthetic-login-page" for identity in source_ids}
    evidence_map = {}
    for case in standardized:
        identity = SourceIdentity(case.source_filename, case.worksheet_name, case.excel_row_number)
        lines = case.test_steps.splitlines()
        evidence_map[identity] = (
            StepReadinessEvidence(1, lines[0], ReadinessAction.NAVIGATE),
            StepReadinessEvidence(
                2, lines[1], ReadinessAction.CLICK,
                locator_name="synthetic-login-button",
            ),
        )
    contexts = build_readiness_contexts(
        standardized,
        config,
        environment_id="saucedemo-synthetic",
        page_id_by_source=page_map,
        step_evidence_by_source=evidence_map,
        test_data_required_by_source={identity: False for identity in source_ids},
        environ={"SYNTHETIC_SAUCEDEMO_BASE_URL": BASE_URL},
    )
    readiness = assess_automation_readiness(standardized, review_queue, contexts=contexts)
    assert len(readiness.assessments) == 2
    assert all(item.is_fully_ready for item in readiness.assessments)

    planning = plan_automation_actions(
        standardized,
        review_queue,
        config,
        environment_id="saucedemo-synthetic",
        page_id_by_source=page_map,
        step_evidence_by_source=evidence_map,
        test_data_required_by_source={identity: False for identity in source_ids},
        environ={"SYNTHETIC_SAUCEDEMO_BASE_URL": BASE_URL},
    )
    assert len(planning.plans) == 2
    generated = generate_playwright_scripts(planning, config, review_queue=review_queue)
    assert len(generated.scripts) == 2
    assert all(validate_playwright_script(script.content).is_valid for script in generated.scripts)

    output = tmp_path / "script-export"
    exported = export_validated_scripts(
        generated.scripts, output, review_queue=review_queue, configuration=config,
    )

    assert len(exported.exported_entries) == 2
    assert all(entry.is_valid and entry.exported for entry in exported.entries)
    assert {entry.source_identity.excel_row_number for entry in exported.entries} == {2, 3}
    assert len({entry.relative_path for entry in exported.entries}) == 2
    for entry in exported.entries:
        content = (output / entry.relative_path).read_text(encoding="utf-8")
        assert validate_playwright_script(content).is_valid
        assert f"'excel_row_number': {entry.source_identity.excel_row_number}" in content
        assert "https://saucedemo.synthetic.test" not in content
        assert "_validated_destination(" in content
        assert 'page.context.route("**/*", _guard_navigation)' in content
        assert "page.goto(_destination)" in content and ".click()" in content

    assert source_path.read_bytes() == source_bytes
    assert [case.original_data for case in standardized] == source_values_before
    for item in queue_items:
        assert review_queue.store.get(item.review_item_id).status.value == "Approved"
        assert review_queue.events(item.review_item_id) == events_before[item.review_item_id]
