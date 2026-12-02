"""Offline script-generation and AST safety tests using synthetic plans."""

from dataclasses import replace

import pytest

from src.qa_analyst.automation import (
    ActionPlanningResult,
    ReadinessAction,
    SourceIdentity,
    StepReadinessEvidence,
    generate_playwright_scripts,
    validate_playwright_script,
)
from src.qa_analyst.automation.configuration_models import LocatorStrategy, VerificationStatus
from tests.test_automation_action_planner import (
    _approved_queue,
    _case,
    _configuration,
    _evidence,
    _identity,
    _plan,
)


def _scriptable_planning(tmp_path, configuration=None):
    case = _case(steps=(
        "1. Open the SauceDemo synthetic login page\n"
        "2. Click the synthetic login button\n"
        "3. Confirm the synthetic login button is visible"
    ))
    queue, _ = _approved_queue(tmp_path, [case])
    lines = case.test_steps.splitlines()
    evidence = (
        StepReadinessEvidence(1, lines[0], ReadinessAction.NAVIGATE),
        StepReadinessEvidence(2, lines[1], ReadinessAction.CLICK,
                              locator_name="synthetic-login-button"),
        StepReadinessEvidence(3, lines[2], ReadinessAction.ASSERT_VISIBLE,
                              locator_name="synthetic-login-button"),
    )
    planning = _plan(
        tmp_path,
        [case],
        queue,
        config=configuration,
        evidence_mapping={_identity(case): evidence},
    )
    return case, queue, planning


def test_generates_deterministic_valid_script_with_traceability_and_registry_locator(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    configuration = _configuration()

    first = generate_playwright_scripts(planning, configuration, review_queue=queue)
    second = generate_playwright_scripts(planning, configuration, review_queue=queue)

    assert len(first.scripts) == 1
    assert first.exclusions == ()
    script = first.scripts[0]
    assert script == second.scripts[0]
    assert script.filename.endswith(".py")
    assert script.sha256 == second.scripts[0].sha256
    assert validate_playwright_script(script.content).is_valid
    assert "SOURCE_TRACEABILITY =" in script.content
    assert "synthetic.xlsx" in script.content
    assert "'excel_row_number': 2" in script.content
    assert "_validated_destination(os.environ['SYNTHETIC_SAUCEDEMO_BASE_URL'], '/synthetic-login')" in script.content
    assert "ALLOWED_HOSTS = (('saucedemo.synthetic.test', None),)" in script.content
    assert "ALLOW_PRODUCTION = False" in script.content
    assert 'page.context.route("**/*", _guard_navigation)' in script.content
    assert "get_by_role('button', name='Synthetic Log in').click()" in script.content
    assert "to_be_visible()" in script.content
    assert "https://saucedemo.synthetic.test" not in script.content
    assert "playwright" in script.content
    assert "page.goto" in script.content


@pytest.mark.parametrize(
    ("strategy", "value", "accessible_name", "expected_call"),
    [
        (LocatorStrategy.CSS, "button.synthetic", None, "page.locator('button.synthetic')"),
        (LocatorStrategy.ROLE, "button", "Synthetic Log in",
         "page.get_by_role('button', name='Synthetic Log in')"),
        (LocatorStrategy.LABEL, "Synthetic Log in", None, "page.get_by_label('Synthetic Log in')"),
        (LocatorStrategy.PLACEHOLDER, "Synthetic placeholder", None,
         "page.get_by_placeholder('Synthetic placeholder')"),
        (LocatorStrategy.TEXT, "Synthetic Log in", None, "page.get_by_text('Synthetic Log in')"),
        (LocatorStrategy.TEST_ID, "synthetic-login-button", None,
         "page.get_by_test_id('synthetic-login-button')"),
    ],
)
def test_verified_locator_strategies_render_through_allowlisted_apis(
    tmp_path, strategy, value, accessible_name, expected_call,
):
    config = _configuration()
    button = replace(
        config.locators[1],
        strategy=strategy,
        value=value,
        accessible_name=accessible_name,
    )
    config = replace(config, locators=(config.locators[0], button))
    _case_record, queue, planning = _scriptable_planning(tmp_path, config)

    result = generate_playwright_scripts(planning, config, review_queue=queue)

    assert len(result.scripts) == 1
    assert expected_call + ".click()" in result.scripts[0].content
    assert validate_playwright_script(result.scripts[0].content).is_valid


def test_unverified_locator_reference_never_generates_script(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    result = generate_playwright_scripts(
        planning,
        _configuration(locator_status=VerificationStatus.UNVERIFIED),
        review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "configuration_provenance_changed"

    original = _configuration()
    alternate = replace(original.locators[1], value="button.synthetic-alternate")
    changed_config = replace(original, locators=(original.locators[0], alternate))
    changed = generate_playwright_scripts(planning, changed_config, review_queue=queue)
    assert changed.scripts == ()
    assert changed.exclusions[0].code == "configuration_provenance_changed"


@pytest.mark.parametrize("reject", [False, True])
def test_approval_revoked_after_planning_blocks_script_generation(tmp_path, reject):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    queue.request_clarification(
        plan.review_item_id, "Synthetic clarification required", reviewer="synthetic-reviewer",
    )
    if reject:
        queue.reject(plan.review_item_id, "Synthetic rejection", reviewer="synthetic-reviewer")

    result = generate_playwright_scripts(planning, _configuration(), review_queue=queue)

    assert result.scripts == ()
    assert result.exclusions[0].code == "approval_not_current"


def test_new_approval_event_does_not_revalidate_an_old_plan(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    queue.request_clarification(
        plan.review_item_id, "Synthetic clarification required", reviewer="synthetic-reviewer",
    )
    queue.approve(plan.review_item_id, reviewer="synthetic-reviewer")

    result = generate_playwright_scripts(planning, _configuration(), review_queue=queue)

    assert result.scripts == ()
    assert result.exclusions[0].code == "approval_event_stale"


def test_forged_review_record_and_stale_snapshot_are_rejected(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]

    forged = replace(plan, review_item_id="standardized_case:forged")
    result = generate_playwright_scripts(
        ActionPlanningResult((forged,), ()), _configuration(), review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "approval_record_missing"

    stale = replace(plan, approved_snapshot_hash="0" * 64)
    result = generate_playwright_scripts(
        ActionPlanningResult((stale,), ()), _configuration(), review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "approved_snapshot_stale"


def test_plan_metadata_and_source_steps_must_match_approved_snapshot(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]

    forged_title = replace(plan, title="Unapproved synthetic behavior")
    result = generate_playwright_scripts(
        ActionPlanningResult((forged_title,), ()), _configuration(), review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "approved_snapshot_mismatch"

    forged_step = replace(plan.actions[1], source_step="Invented synthetic instruction")
    forged_plan = replace(plan, actions=(plan.actions[0], forged_step, *plan.actions[2:]))
    result = generate_playwright_scripts(
        ActionPlanningResult((forged_plan,), ()), _configuration(), review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "approved_step_mismatch"


def test_correct_ordered_source_step_reference_is_accepted(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)

    result = generate_playwright_scripts(planning, _configuration(), review_queue=queue)

    assert len(result.scripts) == 1
    assert result.exclusions == ()


def test_step_text_from_another_step_in_same_case_is_rejected(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    wrong_step = replace(plan.actions[1], source_step=plan.actions[2].source_step)
    forged_plan = replace(plan, actions=(plan.actions[0], wrong_step, plan.actions[2]))

    result = generate_playwright_scripts(
        ActionPlanningResult((forged_plan,), ()), _configuration(), review_queue=queue,
    )

    assert result.scripts == ()
    assert result.exclusions[0].code == "approved_step_mismatch"


@pytest.mark.parametrize("step_number", [None, 0, -1, 4, True])
def test_missing_or_invalid_source_step_number_is_rejected(tmp_path, step_number):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    invalid_step = replace(plan.actions[1], step_number=step_number)
    forged_plan = replace(plan, actions=(plan.actions[0], invalid_step, plan.actions[2]))

    result = generate_playwright_scripts(
        ActionPlanningResult((forged_plan,), ()), _configuration(), review_queue=queue,
    )

    assert result.scripts == ()
    assert "approved_step_number_invalid" in {item.code for item in result.exclusions}


def test_empty_approved_source_step_reference_is_rejected(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    empty_step = replace(plan.actions[1], source_step="  ")
    forged_plan = replace(plan, actions=(plan.actions[0], empty_step, plan.actions[2]))

    result = generate_playwright_scripts(
        ActionPlanningResult((forged_plan,), ()), _configuration(), review_queue=queue,
    )

    assert result.scripts == ()
    assert "approved_step_mismatch" in {item.code for item in result.exclusions}


def test_fill_select_and_assert_value_actions_are_excluded_without_references(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    for action in (ReadinessAction.FILL, ReadinessAction.SELECT,
                   ReadinessAction.ASSERT_TEXT, ReadinessAction.ASSERT_VALUE):
        changed = replace(plan.actions[1], action=action)
        modified_plan = replace(plan, actions=(plan.actions[0], changed, plan.actions[2]))
        result = generate_playwright_scripts(
            ActionPlanningResult((modified_plan,), ()), _configuration(), review_queue=queue,
        )
        assert result.scripts == ()
        assert result.exclusions[0].code == "action_data_reference_missing"


@pytest.mark.parametrize("source", [
    "import os\nimport subprocess\n",
    "from os import system\n",
    "import os\nfrom playwright.sync_api import *\n",
    "import os\nfrom playwright.sync_api import Page, expect\n\nSOURCE_TRACEABILITY = {}\n\n"
    "def test_case_2_12345678(page: Page) -> None:\n    page.evaluate('dangerous')\n",
    "import os\nfrom playwright.sync_api import Page, expect\n\nSOURCE_TRACEABILITY = {}\n\n"
    "def test_case_2_12345678(page: Page) -> None:\n    __import__('os').system('true')\n",
    "import os\nfrom playwright.sync_api import Page, expect\n\nSOURCE_TRACEABILITY = {}\n\n"
    "def test_case_2_12345678(page: Page) -> None:\n    open('secret')\n",
    "import os\nfrom playwright.sync_api import Page, expect\n\nSOURCE_TRACEABILITY = {}\n\n"
    "def test_case_2_12345678(page: Page) -> None:\n    page.get_by_role('button', foo='bar').click()\n",
])
def test_ast_validator_rejects_non_allowlisted_imports_and_apis(source):
    result = validate_playwright_script(source)
    assert not result.is_valid
    assert result.issues


@pytest.mark.parametrize("source", ["", "not python !!!", "# empty", "x" * 200_001])
def test_ast_validator_rejects_empty_malformed_or_oversized_script(source):
    result = validate_playwright_script(source)
    assert not result.is_valid


def test_ast_validator_rejects_sensitive_literals_without_echoing_them(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    source = generate_playwright_scripts(planning, _configuration(), review_queue=queue).scripts[0].content
    for sensitive in ("https://private.synthetic.test", "password=synthetic-secret-value"):
        mutated = source.replace("synthetic.xlsx", sensitive)
        result = validate_playwright_script(mutated)
        assert not result.is_valid
        assert "sensitive_literal" in {issue.code for issue in result.issues}
        assert sensitive not in repr(result.issues)


def test_ast_validator_rejects_modified_runtime_policy_or_removed_redirect_guard(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    source = generate_playwright_scripts(planning, _configuration(), review_queue=queue).scripts[0].content

    production_enabled = source.replace("ALLOW_PRODUCTION = False", "ALLOW_PRODUCTION = True")
    result = validate_playwright_script(production_enabled)
    assert not result.is_valid
    assert "runtime_policy_invalid" in {issue.code for issue in result.issues}

    guard_removed = source.replace('    page.context.route("**/*", _guard_navigation)\n', "")
    result = validate_playwright_script(guard_removed)
    assert not result.is_valid
    assert "api_not_allowed" in {issue.code for issue in result.issues}


def test_production_marked_environment_is_never_scriptable(tmp_path):
    config = _configuration()
    profile = replace(config.environments[0], name="Synthetic Production Environment")
    production_config = replace(config, environments=(profile,))
    _case_record, queue, planning = _scriptable_planning(tmp_path, production_config)

    result = generate_playwright_scripts(planning, production_config, review_queue=queue)

    assert result.scripts == ()
    assert result.exclusions[0].code == "production_target_forbidden"


def test_invalid_traceability_or_step_order_rejects_script(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    wrong_identity = replace(
        plan,
        source_identity=SourceIdentity("other.xlsx", "Sheet", 2),
    )
    result = generate_playwright_scripts(ActionPlanningResult((wrong_identity,), ()), _configuration(), review_queue=queue)
    assert result.scripts == ()
    assert result.exclusions[0].code == "source_identity_mismatch"

    unordered = replace(plan, actions=(plan.actions[1], plan.actions[0], plan.actions[2]))
    result = generate_playwright_scripts(ActionPlanningResult((unordered,), ()), _configuration(), review_queue=queue)
    assert result.scripts == ()
    assert result.exclusions[0].code == "invalid_step_order"


def test_generated_result_keeps_row_identity_for_duplicate_case_ids(tmp_path):
    first = _case(row=2, test_case_id="DUP")
    second = _case(row=3, test_case_id="DUP")
    queue, _ = _approved_queue(tmp_path, [first, second])
    evidence = {
        _identity(case): _evidence(case) for case in (first, second)
    }
    planning = _plan(tmp_path, [first, second], queue, evidence_mapping=evidence)

    result = generate_playwright_scripts(planning, _configuration(), review_queue=queue)

    assert result.scripts == ()  # FILL has no source-backed value in these plans.
    assert {item.source_identity.excel_row_number for item in result.exclusions} == {2, 3}
    assert all(item.source_identity.source_filename == "synthetic.xlsx" for item in result.exclusions)


def test_duplicate_plans_with_same_source_identity_are_rejected(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]
    result = generate_playwright_scripts(
        ActionPlanningResult((plan, plan), ()), _configuration(),
        review_queue=queue,
    )
    assert result.scripts == ()
    assert len(result.exclusions) == 2
    assert {item.code for item in result.exclusions} == {"duplicate_plan_identity"}


def test_invalid_route_and_execution_enabled_plan_are_rejected(tmp_path):
    _case_record, queue, planning = _scriptable_planning(tmp_path)
    plan = planning.plans[0]

    bad_route = replace(plan.actions[0], route_reference="//outside.synthetic.test")
    result = generate_playwright_scripts(
        ActionPlanningResult((replace(plan, actions=(bad_route, *plan.actions[1:])),), ()),
        _configuration(),
        review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "configured_route_required"

    result = generate_playwright_scripts(
        ActionPlanningResult((replace(plan, execution_enabled=True),), ()),
        _configuration(),
        review_queue=queue,
    )
    assert result.scripts == ()
    assert result.exclusions[0].code == "execution_must_be_disabled"
