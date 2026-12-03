"""Configurable rules for deterministic QA case analysis."""

from dataclasses import dataclass, field

from src.qa_analyst.analysis.results import AnalysisSeverity


@dataclass(frozen=True)
class IncompleteCaseRules:
    """Rules for findings about case completeness and automation readiness."""

    minimum_description_words: int = 3
    vague_phrases: tuple[str, ...] = (
        "test functionality", "verify functionality", "check functionality",
        "test this", "verify this", "check this", "valid details", "invalid details",
        "test case", "scenario", "etc",
    )
    report_absent_optional_fields: bool = False
    enabled_checks: frozenset[str] = frozenset({
        # missing_priority is opt-in: a blank Priority means the case is optional.
        "missing_scenario", "missing_screen", "missing_test_steps",
        "missing_expected_result", "vague_scenario", "insufficient_automation_information",
    })
    severity_by_issue: tuple[tuple[str, AnalysisSeverity], ...] = (
        ("missing_scenario", AnalysisSeverity.CRITICAL),
        ("missing_screen", AnalysisSeverity.WARNING),
        ("missing_priority", AnalysisSeverity.WARNING),
        ("missing_test_steps", AnalysisSeverity.WARNING),
        ("missing_expected_result", AnalysisSeverity.WARNING),
        ("vague_scenario", AnalysisSeverity.WARNING),
        ("insufficient_automation_information", AnalysisSeverity.WARNING),
        ("optional_column_absent", AnalysisSeverity.INFORMATION),
    )

    def __post_init__(self) -> None:
        if self.minimum_description_words < 1:
            raise ValueError("minimum_description_words must be at least 1.")

    def severity_for(self, issue_code: str) -> AnalysisSeverity:
        """Return the configured severity for a finding code."""
        return dict(self.severity_by_issue).get(issue_code, AnalysisSeverity.WARNING)


@dataclass(frozen=True)
class DuplicateRules:
    """Similarity thresholds and candidate-generation limits."""

    very_similar_threshold: float = 0.88
    potential_overlap_threshold: float = 0.72
    minimum_shared_content_tokens: int = 2
    maximum_token_frequency_ratio: float = 0.20
    maximum_candidate_pairs: int = 200_000
    compare_across_screens: bool = False
    generic_phrases: tuple[str, ...] = (
        "test", "testing", "verify", "check", "functionality", "test functionality",
        "verify functionality", "check functionality", "valid details", "invalid details",
        "test case", "scenario", "user creation", "role management",
    )
    stop_words: frozenset[str] = frozenset({
        "a", "an", "and", "are", "as", "at", "be", "by", "check", "for", "from",
        "in", "is", "it", "of", "on", "or", "test", "testing", "that", "the", "this",
        "to", "verify", "with", "when", "whether", "should", "functionality",
    })

    def __post_init__(self) -> None:
        if not 0 <= self.potential_overlap_threshold <= self.very_similar_threshold <= 1:
            raise ValueError("Similarity thresholds must satisfy 0 <= overlap <= very similar <= 1.")
        if self.minimum_shared_content_tokens < 1:
            raise ValueError("minimum_shared_content_tokens must be at least 1.")
        if not 0 < self.maximum_token_frequency_ratio <= 1:
            raise ValueError("maximum_token_frequency_ratio must be in the range (0, 1].")
        if self.maximum_candidate_pairs < 1:
            raise ValueError("maximum_candidate_pairs must be positive.")


@dataclass(frozen=True)
class CoverageCategoryRule:
    """Evidence and applicability terms for one coverage category."""

    category: str
    evidence_keywords: tuple[str, ...]
    applicability_keywords: tuple[str, ...] = ()
    possible_evidence_keywords: tuple[str, ...] = ()
    always_applicable: bool = False

    def __post_init__(self) -> None:
        if not self.category.strip():
            raise ValueError("Coverage category name cannot be empty.")
        if not self.evidence_keywords:
            raise ValueError("Each coverage category needs at least one evidence keyword.")


DEFAULT_COVERAGE_RULES = (
    CoverageCategoryRule("Positive scenarios", ("valid", "success", "successful", "positive", "accept"), ("form", "create", "edit", "wizard", "login", "search", "filter", "list", "table", "user", "role", "license", "template", "application", "instance", "profile", "account")),
    CoverageCategoryRule("Negative scenarios", ("invalid", "negative", "reject", "rejected", "failure", "fail"), ("form", "create", "edit", "wizard", "login", "search", "filter", "list", "table", "user", "role", "license", "template", "application", "instance", "profile", "account", "error")),
    CoverageCategoryRule("Boundary conditions", ("boundary", "minimum", "maximum", "limit", "edge case"), ("form", "input", "create", "edit", "wizard", "filter"), ("length", "range")),
    CoverageCategoryRule("Mandatory field validation", ("mandatory", "required field", "empty field", "blank field"), ("form", "create", "edit", "wizard", "settings", "user", "role", "license", "template"), ("required", "missing field")),
    CoverageCategoryRule("Input validation", ("special character", "input validation", "invalid format", "pattern", "length validation"), ("form", "create", "edit", "input", "settings", "user", "role", "license", "template"), ("invalid", "format", "validation")),
    CoverageCategoryRule("Error handling", ("error message", "error handling", "exception", "failure message", "connection failure"), ("error", "log", "job", "database", "login", "wizard", "import", "export"), ("error", "failure")),
    CoverageCategoryRule("Authentication", ("login", "log in", "sign in", "logout", "password authentication"), ("login", "logout", "authentication", "session", "password", "account"), ("password", "session")),
    CoverageCategoryRule("Authorisation", ("permission", "authorisation", "authorization", "access control"), ("role", "permission", "access", "user"), ("access", "role")),
    CoverageCategoryRule("Role-based permissions", ("role-based", "role based", "assigned role", "role permission"), ("role", "permission", "access"), ("role", "permission")),
    CoverageCategoryRule("Create operations", ("create", "add", "new record", "save new"), ("create", "add", "new", "wizard"), ("save",)),
    CoverageCategoryRule("Read operations", ("retrieve", "view details", "display details", "read record"), ("view", "list", "details", "retrieve", "read"), ("display", "show")),
    CoverageCategoryRule("Update operations", ("update", "edit", "modify", "save changes"), ("update", "edit", "modify", "settings"), ("change",)),
    CoverageCategoryRule("Delete operations", ("delete", "remove", "deletion"), ("delete", "remove"), ("disable",)),
    CoverageCategoryRule("Search", ("search", "search functionality", "search result"), ("search", "list", "table", "grid"), ("filter",)),
    CoverageCategoryRule("Filtering", ("filter", "filtering", "filtered results"), ("filter", "list", "table", "grid"), ("search",)),
    CoverageCategoryRule("Pagination", ("pagination", "next page", "previous page", "records per page"), ("pagination", "list", "table", "audit", "logs"), ("page",)),
    CoverageCategoryRule("Navigation", ("navigation", "navigate", "menu link", "screen navigation"), ("navigation", "menu", "wizard", "dashboard"), ("menu", "screen")),
    CoverageCategoryRule("Data persistence", ("persist", "data persistence", "saved successfully", "retained after refresh"), ("save", "create", "update", "delete", "user", "role", "license", "template", "instance"), ("save", "refresh")),
    CoverageCategoryRule("Integration", ("integration", "integrate", "synchronisation", "synchronization", "import", "export"), ("integration", "import", "export", "sync", "connection", "database", "api"), ("connect",)),
    CoverageCategoryRule("Session handling", ("session timeout", "session expiry", "session expiration", "concurrent session"), ("login", "logout", "session", "authentication", "password"), ("timeout", "expiry")),
)


@dataclass(frozen=True)
class CoverageRules:
    """Configurable set of screen-context coverage rules."""

    categories: tuple[CoverageCategoryRule, ...] = DEFAULT_COVERAGE_RULES

    def __post_init__(self) -> None:
        names = [rule.category.casefold().strip() for rule in self.categories]
        if len(names) != len(set(names)):
            raise ValueError("Coverage category names must be unique.")


@dataclass(frozen=True)
class AnalysisConfig:
    """All deterministic analysis settings in one immutable configuration."""

    minimum_scenarios_per_screen: int = 2
    incomplete: IncompleteCaseRules = field(default_factory=IncompleteCaseRules)
    duplicates: DuplicateRules = field(default_factory=DuplicateRules)
    coverage: CoverageRules = field(default_factory=CoverageRules)

    def __post_init__(self) -> None:
        if self.minimum_scenarios_per_screen < 1:
            raise ValueError("minimum_scenarios_per_screen must be at least 1.")
