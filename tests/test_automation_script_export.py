"""Offline safety tests for exporting validated Playwright scripts."""

from dataclasses import replace

import pytest

from src.qa_analyst.automation import (
    ActionPlanningResult,
    ScriptExportOrganization,
    export_validated_scripts,
    generate_playwright_scripts,
)
from src.qa_analyst.automation.configuration_models import VerificationStatus
from tests.test_automation_script_generation import _scriptable_planning
from tests.test_automation_action_planner import _configuration


def _scripts(tmp_path):
    _case, queue, planning = _scriptable_planning(tmp_path)
    config = _configuration()
    return generate_playwright_scripts(planning, config, review_queue=queue).scripts, queue, config


def test_exports_only_revalidated_scripts_to_module_folder(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    output = tmp_path / "exported"

    result = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)

    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry.is_valid and entry.exported
    assert entry.relative_path.parts[0].startswith("module-saucedemo-synthetic-")
    path = output / entry.relative_path
    assert path.read_text(encoding="utf-8") == scripts[0].content
    assert "SOURCE_TRACEABILITY" in path.read_text(encoding="utf-8")
    assert result.exported_entries == (entry,)


def test_export_fails_closed_without_live_review_and_configuration_context(tmp_path):
    scripts, _queue, _config = _scripts(tmp_path / "source")

    result = export_validated_scripts(scripts, tmp_path / "exported")

    assert not result.entries[0].is_valid
    assert not result.entries[0].exported
    assert "approval_context_required" in {
        item.code for item in result.entries[0].validation_issues
    }
    assert not (tmp_path / "exported").exists()


def test_case_organization_uses_source_row_folder(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    output = tmp_path / "exported"

    result = export_validated_scripts(
        scripts, output, organization=ScriptExportOrganization.TEST_CASE,
        review_queue=queue, configuration=config,
    )

    assert result.entries[0].relative_path.parts[0].startswith("case-2-")
    assert (output / result.entries[0].relative_path).is_file()


def test_modified_script_content_is_revalidated_and_not_exported(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    script = scripts[0]
    tampered = replace(script, content=script.content.replace("page.goto(", "page.evaluate("))

    result = export_validated_scripts((tampered,), tmp_path / "exported", review_queue=queue, configuration=config)

    assert result.entries[0].is_valid is False
    assert result.entries[0].exported is False
    assert result.entries[0].validation_issues
    assert not (tmp_path / "exported").exists()


def test_digest_mismatch_is_rejected_even_when_python_is_valid(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    script = scripts[0]
    tampered = replace(script, content=script.content + "\n")

    result = export_validated_scripts((tampered,), tmp_path / "exported", review_queue=queue, configuration=config)

    assert "content_digest_mismatch" in {issue.code for issue in result.entries[0].validation_issues}
    assert not result.entries[0].exported


def test_unsafe_filename_and_source_mismatch_are_rejected(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    script = scripts[0]
    unsafe = replace(script, filename="../escape.py")
    mismatched = replace(script, source_identity=replace(script.source_identity, excel_row_number=99))

    result = export_validated_scripts((unsafe, mismatched), tmp_path / "exported", review_queue=queue, configuration=config)

    assert {issue.code for issue in result.entries[0].validation_issues} >= {"unsafe_filename"}
    assert {issue.code for issue in result.entries[1].validation_issues} >= {"source_identity_mismatch", "unsafe_filename"}
    assert not (tmp_path / "escape.py").exists()
    assert not result.entries[0].exported and not result.entries[1].exported


def test_modified_plan_metadata_is_rejected_during_export(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    script = scripts[0]
    modified_plan = replace(script.plan, module="../../outside")
    modified_script = replace(script, plan=modified_plan)
    output = tmp_path / "exported"

    result = export_validated_scripts((modified_script,), output, review_queue=queue, configuration=config)

    assert not result.entries[0].exported
    assert "approved_snapshot_mismatch" in {
        item.code for item in result.entries[0].validation_issues
    }


@pytest.mark.parametrize(
    ("tamper", "expected_code"),
    [
        ("other_step", "approved_step_mismatch"),
        ("empty_step", "approved_step_mismatch"),
        ("missing_step_text", "approved_step_mismatch"),
        ("invalid_number", "approved_step_number_invalid"),
        ("missing_number", "approved_step_number_invalid"),
    ],
)
def test_export_rejects_forged_step_reference(tmp_path, tamper, expected_code):
    scripts, queue, config = _scripts(tmp_path / "source")
    script = scripts[0]
    action = script.plan.actions[1]
    if tamper == "other_step":
        action = replace(action, source_step=script.plan.actions[2].source_step)
    elif tamper == "empty_step":
        action = replace(action, source_step=" \t")
    elif tamper == "missing_step_text":
        action = replace(action, source_step=None)
    elif tamper == "invalid_number":
        action = replace(action, step_number=99)
    else:
        action = replace(action, step_number=None)
    forged_plan = replace(
        script.plan,
        actions=(script.plan.actions[0], action, script.plan.actions[2]),
    )
    forged_script = replace(script, plan=forged_plan)

    result = export_validated_scripts(
        (forged_script,), tmp_path / f"exported-{tamper}",
        review_queue=queue, configuration=config,
    )

    assert not result.entries[0].exported
    assert expected_code in {issue.code for issue in result.entries[0].validation_issues}
    assert not (tmp_path / f"exported-{tamper}").exists()


def test_approval_revoked_after_generation_blocks_export(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    queue.request_clarification(
        scripts[0].plan.review_item_id,
        "Synthetic clarification required",
        reviewer="synthetic-reviewer",
    )

    result = export_validated_scripts(
        scripts, tmp_path / "exported", review_queue=queue, configuration=config,
    )

    assert not result.entries[0].exported
    assert "approval_not_current" in {item.code for item in result.entries[0].validation_issues}
    assert not (tmp_path / "exported").exists()


def test_changed_or_unverified_locator_configuration_blocks_export(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    unverified = _configuration(locator_status=VerificationStatus.UNVERIFIED)

    result = export_validated_scripts(
        scripts, tmp_path / "exported", review_queue=queue, configuration=unverified,
    )

    assert not result.entries[0].exported
    assert "configuration_provenance_changed" in {
        item.code for item in result.entries[0].validation_issues
    }

    changed_locator = replace(config.locators[1], value="button.synthetic-alternate")
    changed_config = replace(config, locators=(config.locators[0], changed_locator))
    changed_result = export_validated_scripts(
        scripts, tmp_path / "changed-export", review_queue=queue, configuration=changed_config,
    )
    assert not changed_result.entries[0].exported
    assert "configuration_provenance_changed" in {
        item.code for item in changed_result.entries[0].validation_issues
    }


def test_duplicate_filenames_reject_every_collision(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    first = scripts[0]
    second = first
    result = export_validated_scripts((first, second), tmp_path / "exported",
                                      review_queue=queue, configuration=config)

    assert all("duplicate_filename" in {issue.code for issue in entry.validation_issues}
               for entry in result.entries)
    assert not any(entry.exported for entry in result.entries)


def test_existing_destination_is_never_overwritten(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    output = tmp_path / "exported"
    first = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)
    path = output / first.entries[0].relative_path
    path.write_text("preserve existing content", encoding="utf-8")

    second = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)

    assert second.entries[0].is_valid is True
    assert second.entries[0].exported is False
    assert second.entries[0].export_issue.code == "destination_exists"
    assert path.read_text(encoding="utf-8") == "preserve existing content"


def test_existing_symlink_destination_is_not_followed_or_overwritten(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    output = tmp_path / "exported"
    first = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)
    path = output / first.entries[0].relative_path
    path.unlink()
    outside = tmp_path / "outside.py"
    outside.write_text("outside sentinel", encoding="utf-8")
    path.symlink_to(outside)

    result = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)

    assert not result.entries[0].exported
    assert result.entries[0].export_issue.code == "destination_exists"
    assert outside.read_text(encoding="utf-8") == "outside sentinel"


def test_parent_traversal_and_symlink_output_roots_are_rejected(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    traversal = export_validated_scripts(scripts, tmp_path / ".." / "outside", review_queue=queue, configuration=config)
    assert traversal.entries[0].export_issue.code == "unsafe_output_path"

    real_root = tmp_path / "real-root"
    real_root.mkdir()
    link_root = tmp_path / "linked-root"
    link_root.symlink_to(real_root, target_is_directory=True)
    symlink = export_validated_scripts(scripts, link_root, review_queue=queue, configuration=config)
    assert symlink.entries[0].export_issue.code == "output_symlink_rejected"
    assert list(real_root.iterdir()) == []


def test_symlink_group_directory_is_not_followed(tmp_path):
    scripts, queue, config = _scripts(tmp_path / "source")
    output = tmp_path / "exported"
    output.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    # Compute the deterministic path through an initial safe export, then remove its file.
    initial = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)
    module_dir = output / initial.entries[0].relative_path.parts[0]
    (output / initial.entries[0].relative_path).unlink()
    module_dir.rmdir()
    module_dir.symlink_to(target, target_is_directory=True)

    result = export_validated_scripts(scripts, output, review_queue=queue, configuration=config)

    assert result.entries[0].exported is False
    assert result.entries[0].export_issue.code == "export_failed"
    assert list(target.iterdir()) == []


def test_empty_input_does_not_create_output_directory(tmp_path):
    output = tmp_path / "empty-export"

    result = export_validated_scripts((), output)

    assert result.entries == ()
    assert not output.exists()


def test_bad_organization_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        export_validated_scripts((), tmp_path / "export", organization="elsewhere")
