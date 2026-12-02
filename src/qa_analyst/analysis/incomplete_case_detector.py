"""Rule-based detection of incomplete and hard-to-automate test cases."""

import re
from typing import Iterable

from src.qa_analyst.analysis.results import IncompleteCaseFinding
from src.qa_analyst.analysis.rules import IncompleteCaseRules
from src.qa_analyst.analysis.text_utils import case_reference, original_field_text, source_columns
from src.qa_analyst.models.imported_case import ImportedTestCase


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[\w]+", text.casefold(), flags=re.UNICODE))


def _is_vague(scenario: str, rules: IncompleteCaseRules) -> bool:
    words = _words(scenario)
    if len(words) < rules.minimum_description_words:
        return True
    for phrase in rules.vague_phrases:
        phrase_words = _words(phrase)
        if not phrase_words or len(words) > len(phrase_words) + 2:
            continue
        if any(words[index : index + len(phrase_words)] == phrase_words for index in range(len(words) - len(phrase_words) + 1)):
            return True
    return False


def detect_incomplete_cases(
    cases: Iterable[ImportedTestCase], rules: IncompleteCaseRules | None = None
) -> tuple[IncompleteCaseFinding, ...]:
    """Return actionable findings without filling in missing test content.

    Optional steps and expected-result fields are only evaluated when their
    source columns exist. Missing optional columns can be reported as information
    when explicitly enabled, but never create an incomplete finding by default.
    """
    configured = rules or IncompleteCaseRules()
    findings: list[IncompleteCaseFinding] = []
    optional_fields = {"test_steps": ("Test steps", "test_steps"),
                       "expected_result": ("Expected result", "expected_result")}

    for case in cases:
        reference = case_reference(case)
        fields = set(source_columns(case))
        issues: list[tuple[str, str, str]] = []

        if not case.test_scenario or not case.test_scenario.strip():
            issues.append(("missing_scenario", "Missing scenario description", "No scenario description was imported for this source record."))
        elif _is_vague(case.test_scenario, configured):
            issues.append(("vague_scenario", "Scenario description is vague", "The description is short or matches a configured generic phrase; its behavior and expected outcome cannot be determined reliably."))

        if not case.screen_name or not case.screen_name.strip():
            issues.append(("missing_screen", "Missing screen name", "The source record has no screen name, so screen-level grouping and coverage cannot be confirmed."))
        if not case.priority or not case.priority.strip():
            issues.append(("missing_priority", "Missing priority", "The source record has no priority value."))

        missing_present_fields: list[str] = []
        present_automation_fields: list[str] = []
        for field_name, (label, attribute) in optional_fields.items():
            value = getattr(case, attribute)
            source_column_present = field_name in fields
            if source_column_present:
                present_automation_fields.append(field_name)
                if value is None or not str(value).strip():
                    issue_code = "missing_test_steps" if field_name == "test_steps" else "missing_expected_result"
                    issues.append((issue_code, f"Missing {label.lower()}", f"The source workbook contains a {label.lower()} column, but this record has no value in it."))
                    missing_present_fields.append(field_name)
            elif configured.report_absent_optional_fields:
                issues.append(("optional_column_absent", f"Source has no {label.lower()} column", f"No {label.lower()} column was present; no completeness judgment was made for this field."))

        if present_automation_fields and len(missing_present_fields) == len(present_automation_fields):
            issues.append((
                "insufficient_automation_information",
                "Insufficient information for automation",
                "All available step and expected-result fields are empty, so an automation-ready procedure cannot be derived without inventing details.",
            ))

        for issue_code, issue, reason in issues:
            if issue_code not in configured.enabled_checks and not (
                issue_code == "optional_column_absent" and configured.report_absent_optional_fields
            ):
                continue
            findings.append(IncompleteCaseFinding(
                test_case_reference=reference,
                screen_name=original_field_text(case, "screen_name"),
                scenario=reference.original_scenario,
                issue=issue,
                issue_code=issue_code,
                severity=configured.severity_for(issue_code),
                reason=reason,
            ))

    return tuple(findings)
