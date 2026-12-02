"""Collision-safe filesystem export for validated Playwright source only."""

from __future__ import annotations

from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import tempfile

from src.qa_analyst.automation.export_models import (
    ScriptExportEntry,
    ScriptExportIssue,
    ScriptExportOrganization,
    ScriptExportResult,
)
from src.qa_analyst.automation.configuration_models import AutomationConfiguration
from src.qa_analyst.automation.script_generator import validate_generated_script_provenance
from src.qa_analyst.automation.script_models import GeneratedPlaywrightScript, ScriptValidationIssue
from src.qa_analyst.automation.script_validator import validate_playwright_script
from src.qa_analyst.generation.review_queue import ReviewQueueService


_FILENAME = re.compile(r"^test_case_([1-9][0-9]*)_([0-9a-f]{8})\.py$")
_MODULE_SLUG = re.compile(r"[^a-z0-9]+")


def _identity_digest(source_filename: str, worksheet_name: str, row_number: int) -> str:
    identity = "\0".join((source_filename, worksheet_name, str(row_number)))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]


def _module_directory(module: str | None) -> str:
    normalized = (module or "Unassigned").strip().casefold()
    slug = _MODULE_SLUG.sub("-", normalized).strip("-")[:40] or "module"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"module-{slug}-{digest}"


def _case_directory(source_filename: str, worksheet_name: str, row_number: int) -> str:
    return f"case-{row_number}-{_identity_digest(source_filename, worksheet_name, row_number)}"


def _expected_filename(script: GeneratedPlaywrightScript) -> str:
    identity = script.source_identity
    return f"test_case_{identity.excel_row_number}_{_identity_digest(identity.source_filename, identity.worksheet_name, identity.excel_row_number)}.py"


def _validation_issues(
    script: GeneratedPlaywrightScript,
    review_queue: ReviewQueueService | None,
    configuration: AutomationConfiguration | None,
) -> tuple[ScriptValidationIssue, ...]:
    issues = list(validate_playwright_script(script.content).issues)
    issues.extend(validate_generated_script_provenance(script, review_queue, configuration))
    identity = script.source_identity
    if (identity != script.plan.source_identity
            or identity.source_filename != script.plan.source_reference.source_filename
            or identity.worksheet_name != script.plan.source_reference.worksheet_name
            or identity.excel_row_number != script.plan.source_reference.original_row_number):
        issues.append(ScriptValidationIssue(
            "source_identity_mismatch", "Script metadata does not match its action plan traceability.",
        ))
    if (not identity.source_filename.strip() or not identity.worksheet_name.strip()
            or identity.excel_row_number < 1):
        issues.append(ScriptValidationIssue("invalid_source_identity", "Script has an invalid source-row identity."))
    match = _FILENAME.fullmatch(script.filename) if isinstance(script.filename, str) else None
    if (match is None or int(match.group(1)) != identity.excel_row_number
            or script.filename != _expected_filename(script)):
        issues.append(ScriptValidationIssue("unsafe_filename", "Script filename does not match the safe source-derived filename format."))
    if isinstance(script.content, str):
        digest = hashlib.sha256(script.content.encode("utf-8")).hexdigest()
        if digest != script.sha256:
            issues.append(ScriptValidationIssue("content_digest_mismatch", "Script content differs from its generated digest."))
    else:
        issues.append(ScriptValidationIssue("invalid_content", "Script content must be text."))
    if script.plan.execution_enabled:
        issues.append(ScriptValidationIssue("execution_must_be_disabled", "Execution-enabled plans cannot be exported."))
    return tuple(dict.fromkeys(issues))


def _prepare_root(output_directory: str | Path) -> tuple[Path | None, ScriptExportIssue | None]:
    try:
        supplied = Path(output_directory).expanduser()
        if ".." in supplied.parts:
            return None, ScriptExportIssue("unsafe_output_path", "Output directory must not contain parent traversal components.")
        if supplied.is_symlink():
            return None, ScriptExportIssue("output_symlink_rejected", "Output directory cannot be a symbolic link.")
        if supplied.exists() and not supplied.is_dir():
            return None, ScriptExportIssue("output_not_directory", "Output path exists and is not a directory.")
        supplied.mkdir(parents=True, exist_ok=True)
        root = supplied.resolve(strict=True)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None, ScriptExportIssue("output_directory_unavailable", "Output directory could not be prepared safely.")
    return root, None


def _ensure_group_directory(root: Path, name: str) -> Path:
    if Path(name).name != name or name in {".", ".."}:
        raise ValueError("unsafe group directory")
    directory = root / name
    if directory.is_symlink():
        raise ValueError("group path is a symbolic link")
    directory.mkdir(exist_ok=True)
    if not directory.is_dir():
        raise ValueError("group path is not a directory")
    resolved = directory.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError("group path is outside output root")
    return resolved


def _publish_exclusive(target: Path, content: bytes) -> None:
    """Publish without replacement by atomically linking a private temp file."""
    descriptor, temporary_name = tempfile.mkstemp(prefix=".qa-script-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary_name, target)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def export_validated_scripts(
    scripts: tuple[GeneratedPlaywrightScript, ...],
    output_directory: str | Path,
    *,
    organization: ScriptExportOrganization = ScriptExportOrganization.MODULE,
    review_queue: ReviewQueueService | None = None,
    configuration: AutomationConfiguration | None = None,
) -> ScriptExportResult:
    """Revalidate approval, registry and source, then export without overwrite.

    Files are grouped by a sanitized module slug or a source-row identity. Each
    artifact is rechecked with the AST validator and its content digest before
    publication. A live review queue and the configuration used during planning
    are required; missing context fails closed. Existing files and symlinks are
    never replaced.
    """
    if not isinstance(organization, ScriptExportOrganization):
        raise ValueError("organization must be a supported ScriptExportOrganization.")
    artifacts = tuple(scripts)
    validations = [_validation_issues(script, review_queue, configuration) for script in artifacts]
    filename_counts = Counter(
        script.filename.casefold() for script in artifacts if isinstance(script.filename, str)
    )
    duplicate_filenames = {filename for filename, count in filename_counts.items() if count > 1}

    root, root_issue = _prepare_root(output_directory) if any(not issues for issues in validations) else (None, None)
    entries: list[ScriptExportEntry] = []
    for script, issues in zip(artifacts, validations):
        if script.filename.casefold() in duplicate_filenames:
            issues = (*issues, ScriptValidationIssue(
                "duplicate_filename", "Multiple scripts have the same filename; none of the colliding files were exported.",
            ))
        valid = not issues
        if not valid:
            entries.append(ScriptExportEntry(
                script.source_identity, script.filename, False, False,
                validation_issues=tuple(issues),
            ))
            continue
        if root_issue is not None:
            entries.append(ScriptExportEntry(
                script.source_identity, script.filename, True, False,
                export_issue=root_issue,
            ))
            continue
        if root is None:
            entries.append(ScriptExportEntry(
                script.source_identity, script.filename, True, False,
                export_issue=ScriptExportIssue("output_directory_unavailable", "Output directory is unavailable."),
            ))
            continue

        identity = script.source_identity
        group_name = (
            _module_directory(script.plan.module)
            if organization is ScriptExportOrganization.MODULE
            else _case_directory(identity.source_filename, identity.worksheet_name, identity.excel_row_number)
        )
        try:
            directory = _ensure_group_directory(root, group_name)
            target = directory / script.filename
            if target.is_symlink():
                raise FileExistsError("symbolic link target")
            # Approval and registry evidence are rechecked at the write boundary.
            late_issues = _validation_issues(script, review_queue, configuration)
            if late_issues:
                entries.append(ScriptExportEntry(
                    identity, script.filename, False, False,
                    validation_issues=late_issues,
                ))
                continue
            _publish_exclusive(target, script.content.encode("utf-8"))
        except FileExistsError:
            entries.append(ScriptExportEntry(
                identity, script.filename, True, False,
                relative_path=Path(group_name) / script.filename,
                export_issue=ScriptExportIssue("destination_exists", "Destination already exists; existing files are preserved."),
            ))
        except (OSError, RuntimeError, TypeError, ValueError):
            entries.append(ScriptExportEntry(
                identity, script.filename, True, False,
                export_issue=ScriptExportIssue("export_failed", "Script could not be exported safely."),
            ))
        else:
            entries.append(ScriptExportEntry(
                identity, script.filename, True, True,
                relative_path=Path(group_name) / script.filename,
            ))

    return ScriptExportResult(
        output_directory=root or Path(output_directory),
        organization=organization,
        entries=tuple(entries),
        issues=(root_issue,) if root_issue else (),
    )
