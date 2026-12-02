"""Context-aware, rule-based test coverage gap assessment."""

from typing import Iterable

from src.qa_analyst.analysis.results import CoverageFinding, CoverageStatus, ScreenStatistics
from src.qa_analyst.analysis.rules import CoverageCategoryRule, CoverageRules
from src.qa_analyst.analysis.text_utils import case_reference, normalize_scenario_text
from src.qa_analyst.models.imported_case import ImportedTestCase


def _contains_phrase(text: str, phrase: str) -> bool:
    text_tokens = normalize_scenario_text(text).split()
    phrase_tokens = normalize_scenario_text(phrase).split()
    if not phrase_tokens:
        return False

    def token_matches(actual: str, expected: str) -> bool:
        if actual == expected or actual == f"{expected}s" or actual == f"{expected}es":
            return True
        return expected.endswith("y") and actual == f"{expected[:-1]}ies"

    width = len(phrase_tokens)
    return any(
        all(token_matches(actual, expected) for actual, expected in zip(text_tokens[index : index + width], phrase_tokens))
        for index in range(len(text_tokens) - width + 1)
    )


def _first_matching_keyword(text: str, keywords: tuple[str, ...]) -> str | None:
    return next((keyword for keyword in keywords if _contains_phrase(text, keyword)), None)


def _coverage_for_screen(
    screen: ScreenStatistics, rule: CoverageCategoryRule
) -> CoverageFinding:
    context = " ".join((screen.module_name, screen.screen_name))
    has_screen_name = screen.screen_key.screen != ""
    applicable = rule.always_applicable or bool(_first_matching_keyword(context, rule.applicability_keywords))

    if not applicable and not rule.always_applicable and not has_screen_name:
        return CoverageFinding(
            screen_name=None,
            module_name=screen.module_name,
            coverage_category=rule.category,
            status=CoverageStatus.NEEDS_REVIEW,
            matching_test_case_references=(),
            explanation="The screen name is missing, so this category's applicability cannot be determined from screen context.",
            manual_verification_required=True,
        )

    if not applicable:
        return CoverageFinding(
            screen_name=screen.screen_name,
            module_name=screen.module_name,
            coverage_category=rule.category,
            status=CoverageStatus.NOT_APPLICABLE,
            matching_test_case_references=(),
            explanation="Configured screen-context terms do not indicate that this category applies; no application behavior was assumed.",
            manual_verification_required=False,
        )

    matches: list[tuple[ImportedTestCase, str]] = []
    possible_matches: list[tuple[ImportedTestCase, str]] = []
    for case in screen.test_cases:
        scenario = case.test_scenario or ""
        evidence = _first_matching_keyword(scenario, rule.evidence_keywords)
        if evidence:
            matches.append((case, evidence))
            continue
        possible = _first_matching_keyword(scenario, rule.possible_evidence_keywords)
        if possible:
            possible_matches.append((case, possible))

    if matches:
        return CoverageFinding(
            screen_name=screen.screen_name,
            module_name=screen.module_name,
            coverage_category=rule.category,
            status=CoverageStatus.COVERED,
            matching_test_case_references=tuple(case_reference(case) for case, _ in matches),
            explanation=f"{len(matches)} scenario(s) contain configured evidence, including '{matches[0][1]}'. This is description-based evidence only.",
            manual_verification_required=False,
        )
    if possible_matches:
        return CoverageFinding(
            screen_name=screen.screen_name,
            module_name=screen.module_name,
            coverage_category=rule.category,
            status=CoverageStatus.POSSIBLY_COVERED,
            matching_test_case_references=tuple(case_reference(case) for case, _ in possible_matches),
            explanation=f"{len(possible_matches)} scenario(s) contain related terms, including '{possible_matches[0][1]}', but lack direct configured evidence.",
            manual_verification_required=True,
        )

    return CoverageFinding(
        screen_name=screen.screen_name,
        module_name=screen.module_name,
        coverage_category=rule.category,
        status=CoverageStatus.NOT_EVIDENT,
        matching_test_case_references=(),
        explanation="No scenario description contains the configured evidence terms. This is a potential gap, not proof that the application lacks this behavior.",
        manual_verification_required=True,
    )


def analyze_coverage(
    screens: Iterable[ScreenStatistics], rules: CoverageRules | None = None
) -> tuple[CoverageFinding, ...]:
    """Assess configured categories for each screen using its name and cases."""
    configured = rules or CoverageRules()
    return tuple(
        _coverage_for_screen(screen, rule)
        for screen in screens
        for rule in configured.categories
    )
