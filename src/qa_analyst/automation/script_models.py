"""Immutable result types for validated, generated Playwright source."""

from dataclasses import dataclass, field

from src.qa_analyst.automation.planning_models import AutomationActionPlan
from src.qa_analyst.automation.models import SourceIdentity


@dataclass(frozen=True)
class ScriptValidationIssue:
    """Sanitized AST validation finding; source fragments are never included."""

    code: str
    message: str
    line_number: int | None = None


@dataclass(frozen=True)
class ScriptValidationResult:
    """Result of checking a script against the restricted Playwright subset."""

    is_valid: bool
    issues: tuple[ScriptValidationIssue, ...] = ()


@dataclass(frozen=True)
class GeneratedPlaywrightScript:
    """Generated Python source and traceability, separate from source cases."""

    plan: AutomationActionPlan
    source_identity: SourceIdentity
    filename: str
    content: str = field(repr=False)
    sha256: str


@dataclass(frozen=True)
class ScriptGenerationExclusion:
    """Plan excluded from source generation with a safe explanation."""

    source_identity: SourceIdentity
    code: str
    explanation: str


@dataclass(frozen=True)
class ScriptGenerationResult:
    """Validated scripts and plans rejected for missing or unsafe inputs."""

    scripts: tuple[GeneratedPlaywrightScript, ...]
    exclusions: tuple[ScriptGenerationExclusion, ...]
