"""Offline tests for approved, row-bound Playwright action data references."""

from dataclasses import replace
from copy import deepcopy
import json

from src.qa_analyst.automation import (
    ActionDataParameter,
    ActionDataReference,
    ReadinessAction,
    StepReadinessEvidence,
    TestDataReference as DataReference,
    TestDataReferenceType as DataReferenceType,
    VerificationMetadata,
    generate_playwright_scripts,
    validate_playwright_script,
    export_validated_scripts,
)
from src.qa_analyst.automation.configuration import validate_automation_configuration
from src.qa_analyst.automation.configuration import parse_automation_configuration
from src.qa_analyst.automation.configuration_models import LocatorDefinition, LocatorStrategy
from src.qa_analyst.automation.provenance import validate_plan_provenance
from tests.test_automation_action_planner import (
    _approved_queue,
    _case,
    _configuration,
    _identity,
    _plan,
)


VERIFIED = VerificationMetadata("synthetic-data-reviewer", "2026-12-02T12:00:00+05:30")
SECRET_SENTINEL = "synthetic-runtime-secret-value-do-not-embed"


def _data_configuration(case, approved_hash, *, value_approved=True):
    base = _configuration()
    profile = base.environments[0]
    select_locator = LocatorDefinition(
        "synthetic-select-field", base.pages[0].page_id, profile.environment_id,
        LocatorStrategy.CSS, "select.synthetic-choice", base.locators[0].verification_status,
        base.locators[0].verification,
    )
    value_refs = tuple(
        DataReference(
            reference_id=f"synthetic-value-{index}",
            environment_id=profile.environment_id,
            reference_type=DataReferenceType.ENVIRONMENT_VARIABLE,
            reference=f"SYNTHETIC_ACTION_VALUE_{index}",
            approved=value_approved,
            approval=VERIFIED if value_approved else None,
        )
        for index in range(1, 5)
    )
    specs = (
        (2, ReadinessAction.FILL, ActionDataParameter.INPUT_VALUE, value_refs[0].reference_id),
        (3, ReadinessAction.SELECT, ActionDataParameter.SELECT_LABEL, value_refs[1].reference_id),
        (4, ReadinessAction.ASSERT_TEXT, ActionDataParameter.EXPECTED_TEXT, value_refs[2].reference_id),
        (5, ReadinessAction.ASSERT_VALUE, ActionDataParameter.EXPECTED_VALUE, value_refs[3].reference_id),
    )
    bindings = tuple(
        ActionDataReference(
            binding_id=f"synthetic-binding-{step}",
            source_filename=case.source_filename,
            worksheet_name=case.worksheet_name,
            excel_row_number=case.excel_row_number,
            approved_snapshot_hash=approved_hash,
            step_number=step,
            action=action,
            parameter=parameter,
            test_data_reference_id=reference_id,
            environment_id=profile.environment_id,
            approved=True,
            approval=VERIFIED,
        )
        for step, action, parameter, reference_id in specs
    )
    return replace(
        base,
        locators=(*base.locators, select_locator),
        test_data_references=value_refs,
        action_data_references=bindings,
    )


def _case_and_queue(tmp_path):
    steps = (
        "1. Open the synthetic SauceDemo page\n"
        "2. Enter the approved synthetic username\n"
        "3. Select the approved synthetic option\n"
        "4. Confirm the expected synthetic status text\n"
        "5. Confirm the expected synthetic field value"
    )
    case = _case(2, test_case_id="SYN-ACTION-DATA", steps=steps)
    queue, items = _approved_queue(tmp_path, [case])
    return case, queue, items[0]


def _planning(case, queue, config):
    lines = case.test_steps.splitlines()
    evidence = (
        StepReadinessEvidence(1, lines[0], ReadinessAction.NAVIGATE),
        StepReadinessEvidence(2, lines[1], ReadinessAction.FILL, locator_name="synthetic-username-field"),
        StepReadinessEvidence(3, lines[2], ReadinessAction.SELECT, locator_name="synthetic-select-field"),
        StepReadinessEvidence(4, lines[3], ReadinessAction.ASSERT_TEXT, locator_name="synthetic-login-button"),
        StepReadinessEvidence(5, lines[4], ReadinessAction.ASSERT_VALUE, locator_name="synthetic-username-field"),
    )
    return _plan(
        None, [case], queue, config=config,
        evidence_mapping={_identity(case): evidence},
    )


def test_all_four_value_actions_generate_valid_scripts_without_embedding_values(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    source_before = (deepcopy(case.original_data), deepcopy(case.original_values))
    history_before = queue.events(review_item.review_item_id)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)

    result = generate_playwright_scripts(planning, config, review_queue=queue)

    assert len(result.scripts) == 1
    script = result.scripts[0]
    assert validate_playwright_script(script.content).is_valid
    assert "_perform_value_action(page.locator(\"[data-testid='synthetic-username']\"), 'fill', TEST_DATA_VALUES['synthetic-binding-2'])" in script.content
    assert "_perform_value_action(page.locator('select.synthetic-choice'), 'select', TEST_DATA_VALUES['synthetic-binding-3'])" in script.content
    assert "'assert_text', TEST_DATA_VALUES['synthetic-binding-4']" in script.content
    assert "'assert_value', TEST_DATA_VALUES['synthetic-binding-5']" in script.content
    assert "_required_test_data('SYNTHETIC_ACTION_VALUE_1')" in script.content
    assert 'raise RuntimeError("Approved value action failed.") from None' in script.content
    assert SECRET_SENTINEL not in script.content
    assert SECRET_SENTINEL not in repr(script)
    assert "excel_row_number': 2" in script.content
    assert 'value is None or value == ""' in script.content
    assert source_before == (case.original_data, case.original_values)
    assert queue.events(review_item.review_item_id) == history_before


def test_value_action_scripts_pass_export_revalidation(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    scripts = generate_playwright_scripts(planning, config, review_queue=queue).scripts

    result = export_validated_scripts(
        scripts, tmp_path / "approved-scripts", review_queue=queue, configuration=config,
    )

    assert len(result.entries) == 1
    assert result.entries[0].is_valid is True
    assert result.entries[0].exported is True


def test_missing_reference_does_not_generate_script(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = replace(_data_configuration(case, review_item.content_hash), action_data_references=())
    planning = _planning(case, queue, config)

    result = generate_playwright_scripts(planning, config, review_queue=queue)

    assert result.scripts == ()
    assert "action_data_reference_missing" in {item.code for item in result.exclusions}


def test_unapproved_value_reference_is_rejected(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash, value_approved=False)
    planning = _planning(case, queue, config)

    assert planning.plans == ()
    assert planning.exclusions[0].code == "value_reference_unapproved"


def test_unapproved_source_action_binding_is_rejected(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    binding = replace(config.action_data_references[0], approved=False, approval=None)
    config = replace(config, action_data_references=(binding, *config.action_data_references[1:]))
    planning = _planning(case, queue, config)

    assert planning.plans == ()
    assert planning.exclusions[0].code == "action_data_reference_unapproved"


def test_stale_binding_approval_and_mismatched_source_row_are_rejected(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    stale = _data_configuration(case, "0" * 64)
    stale_result = _planning(case, queue, stale)
    assert stale_result.plans == ()
    assert stale_result.exclusions[0].code == "action_data_reference_stale"

    config = _data_configuration(case, review_item.content_hash)
    wrong_row = replace(config.action_data_references[0], excel_row_number=case.excel_row_number + 1)
    config = replace(config, action_data_references=(wrong_row, *config.action_data_references[1:]))
    planning = _planning(case, queue, config)
    script_result = generate_playwright_scripts(planning, config, review_queue=queue)
    assert script_result.scripts == ()
    assert "action_data_reference_missing" in {item.code for item in script_result.exclusions}


def test_invalid_parameter_binding_is_reported_by_configuration_validation(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    invalid = replace(config.action_data_references[0], parameter=ActionDataParameter.EXPECTED_TEXT)
    config = replace(config, action_data_references=(invalid, *config.action_data_references[1:]))

    codes = {item.code for item in validate_automation_configuration(config).issues}

    assert "invalid_parameter_binding" in codes


def test_action_data_configuration_json_round_trips_with_immutable_references(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    from dataclasses import asdict

    parsed = parse_automation_configuration(json.loads(json.dumps(asdict(config))))

    assert parsed.action_data_references == config.action_data_references
    assert parsed.test_data_references == config.test_data_references


def test_approval_revocation_after_planning_blocks_value_script(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    queue.request_clarification(review_item.review_item_id, "Synthetic follow-up", reviewer="synthetic-reviewer")

    result = generate_playwright_scripts(planning, config, review_queue=queue)

    assert result.scripts == ()
    assert "approval_not_current" in {item.code for item in result.exclusions}


def test_action_value_binding_cannot_be_forged_after_planning(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    plan = planning.plans[0]
    forged_action = replace(plan.actions[1], data_reference_binding_id="unknown-binding")
    forged_plan = replace(plan, actions=(plan.actions[0], forged_action, *plan.actions[2:]))

    issues = validate_plan_provenance(forged_plan, queue, config)

    assert "action_data_reference_missing" in {item.code for item in issues}


def test_changed_action_binding_configuration_invalidates_approved_plan(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    changed_binding = replace(config.action_data_references[0], test_data_reference_id="synthetic-value-2")
    changed_config = replace(
        config,
        action_data_references=(changed_binding, *config.action_data_references[1:]),
    )

    result = generate_playwright_scripts(planning, changed_config, review_queue=queue)

    assert result.scripts == ()
    assert "configuration_provenance_changed" in {item.code for item in result.exclusions}


def test_ambiguous_action_parameter_bindings_are_rejected(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    duplicate = replace(config.action_data_references[0], binding_id="synthetic-duplicate-binding")
    config = replace(config, action_data_references=(*config.action_data_references, duplicate))

    report = validate_automation_configuration(config)

    assert not report.is_valid
    assert "duplicate_action_binding" in {item.code for item in report.issues}


def test_unsupported_actions_remain_rejected_by_script_generation(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    plan = planning.plans[0]
    unsupported = replace(plan.actions[1], action="submit")
    forged = replace(plan, actions=(plan.actions[0], unsupported, *plan.actions[2:]))

    result = generate_playwright_scripts(replace(planning, plans=(forged,)), config, review_queue=queue)

    assert result.scripts == ()
    assert "unsupported_action" in {item.code for item in result.exclusions}


def test_generated_ast_rejects_direct_or_unapproved_value_access():
    source = "import os\nvalue = os.environ['SYNTHETIC_SECRET']\n"

    result = validate_playwright_script(source)

    assert not result.is_valid
    assert result.issues


def test_ast_rejects_action_data_lookup_without_matching_runtime_reference(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    script = generate_playwright_scripts(planning, config, review_queue=queue).scripts[0]
    altered = script.content.replace("TEST_DATA_VALUES['synthetic-binding-2']", "TEST_DATA_VALUES['unbound-value']")

    result = validate_playwright_script(altered)

    assert not result.is_valid
    assert "api_not_allowed" in {item.code for item in result.issues}


def test_ast_rejects_direct_value_action_that_bypasses_sanitized_helper(tmp_path):
    case, queue, review_item = _case_and_queue(tmp_path)
    config = _data_configuration(case, review_item.content_hash)
    planning = _planning(case, queue, config)
    script = generate_playwright_scripts(planning, config, review_queue=queue).scripts[0]
    safe_call = (
        "_perform_value_action(page.locator(\"[data-testid='synthetic-username']\"), "
        "'fill', TEST_DATA_VALUES['synthetic-binding-2'])"
    )
    unsafe_call = "page.locator(\"[data-testid='synthetic-username']\").fill(os.environ['SYNTHETIC_ACTION_VALUE_1'])"

    result = validate_playwright_script(script.content.replace(safe_call, unsafe_call))

    assert not result.is_valid
    assert "api_not_allowed" in {item.code for item in result.issues}
