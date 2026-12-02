"""Result types for safe export of validated Playwright scripts."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from src.qa_analyst.automation.models import SourceIdentity
from src.qa_analyst.automation.script_models import ScriptValidationIssue


class ScriptExportOrganization(str, Enum):
    """Directory layout for exported scripts."""

    MODULE = "module"
    TEST_CASE = "test_case"


@dataclass(frozen=True)
class ScriptExportIssue:
    """Safe filesystem or collision issue without source contents."""

    code: str
    message: str


@dataclass(frozen=True)
class ScriptExportEntry:
    """Validation and publication report for one generated script."""

    source_identity: SourceIdentity
    filename: str
    is_valid: bool
    exported: bool
    relative_path: Path | None = None
    validation_issues: tuple[ScriptValidationIssue, ...] = ()
    export_issue: ScriptExportIssue | None = None


@dataclass(frozen=True)
class ScriptExportResult:
    """Complete report for one explicit-path export request."""

    output_directory: Path
    organization: ScriptExportOrganization
    entries: tuple[ScriptExportEntry, ...]
    issues: tuple[ScriptExportIssue, ...] = ()

    @property
    def exported_entries(self) -> tuple[ScriptExportEntry, ...]:
        """Entries whose files were published successfully."""
        return tuple(entry for entry in self.entries if entry.exported)
