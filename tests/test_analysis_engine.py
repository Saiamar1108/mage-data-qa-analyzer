"""Offline tests for grouping, completeness, duplicates, and coverage analysis."""

from datetime import datetime
import json
from time import perf_counter
from dataclasses import replace

from src.qa_analyst.analysis.coverage_analyzer import analyze_coverage
from src.qa_analyst.analysis.duplicate_detector import detect_potential_duplicates
from src.qa_analyst.analysis.incomplete_case_detector import detect_incomplete_cases
from src.qa_analyst.analysis.results import AnalysisSeverity, CoverageStatus, DuplicateMatchCategory
from src.qa_analyst.analysis.rules import (
    AnalysisConfig,
    CoverageCategoryRule,
    CoverageRules,
    DuplicateRules,
    IncompleteCaseRules,
)
from src.qa_analyst.analysis.test_case_analyzer import (
    AmbiguousScreenError,
    TestCaseAnalyzer as CaseAnalyzer,
    analyze_test_cases,
    generate_module_wise_statistics,
    generate_screen_wise_statistics,
    get_all_modules,
    get_all_screens,
    get_test_cases_by_module,
    get_test_cases_by_screen,
)
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus


def make_case(
    row: int,
    scenario: str | None,
    screen: str | None = "Users",
    module: str | None = "Admin",
    *,
    priority: str | None = "P1",
    steps: str | None = None,
    expected: str | None = None,
    include_steps_column: bool = False,
    include_expected_column: bool = False,
    status: ValidationStatus = ValidationStatus.VALID,
) -> ImportedTestCase:
    original = {
        "Test Case ID": f"TC-{row}",
        "Test Scenario": scenario,
        "Screen Name": screen,
        "Module": module,
        "Priority": priority,
    }
    if include_steps_column:
        original["Test Steps"] = steps
    if include_expected_column:
        original["Expected Result"] = expected
    return ImportedTestCase(
        test_case_id=f"TC-{row}",
        test_scenario=scenario.strip() if scenario and scenario.strip() else None,
        screen_name=screen.strip() if screen and screen.strip() else None,
        module=module.strip() if module and module.strip() else None,
        priority=priority.strip() if priority and priority.strip() else None,
        test_steps=steps.strip() if steps and steps.strip() else None,
        expected_result=expected.strip() if expected and expected.strip() else None,
        source_filename="synthetic.xlsx",
        worksheet_name="Cases",
        source_row_number=row,
        validation_status=status,
        validation_issues=(),
        original_data=original,
    )


def test_groups_by_module_and_screen_with_case_and_whitespace_normalization():
    cases = [
        make_case(2, "Create user successfully", " Users ", "Admin"),
        make_case(3, "Delete user successfully", "users", " admin "),
        make_case(4, "Create role successfully", "Roles", "Admin"),
        make_case(5, "Create profile successfully", "Users", "Profiles"),
    ]

    screens = generate_screen_wise_statistics(cases)
    modules = generate_module_wise_statistics(cases)

    assert [(item.module_name, item.screen_name, item.total_test_cases) for item in screens] == [
        ("Admin", "Users", 2), ("Admin", "Roles", 1), ("Profiles", "Users", 1)
    ]
    assert [(item.module_name, item.total_test_cases, item.screen_count) for item in modules] == [
        ("Admin", 3, 2), ("Profiles", 1, 1)
    ]
    assert screens[0].original_screen_names == (" Users ", "users")
    assert screens[0].original_module_names == ("Admin", " admin ")


def test_grouping_does_not_fuzzy_merge_similarly_named_screens():
    cases = [
        make_case(2, "Create user record", "User"),
        make_case(3, "Create user record", "Users"),
        make_case(4, "Create user record", "User Management"),
    ]
    assert len(get_all_screens(cases)) == 3
    assert [stat.total_test_cases for stat in generate_screen_wise_statistics(cases)] == [1, 1, 1]


def test_missing_module_and_screen_have_explicit_groups_and_lookups():
    cases = [
        make_case(2, "Create an account", None, None),
        make_case(3, "Update an account", "  ", None),
    ]
    assert get_all_modules(cases) == ("(Unspecified module)",)
    assert get_all_screens(cases)[0].screen == ""
    assert len(get_test_cases_by_screen(cases, None, module_name=None)) == 2
    assert get_test_cases_by_module(cases, None) == tuple(cases)
    summary = analyze_test_cases(cases).screen_analyses[0].coverage_summary
    assert summary[CoverageStatus.NEEDS_REVIEW.value] > 0
    assert sum(summary.values()) == len(AnalysisConfig().coverage.categories)


def test_screen_lookup_requires_module_when_same_label_occurs_in_distinct_modules():
    cases = [make_case(2, "Create user record", "Users", "Admin"), make_case(3, "Create user record", "Users", "Support")]
    try:
        get_test_cases_by_screen(cases, "users")
    except AmbiguousScreenError as exc:
        assert "multiple modules" in str(exc)
    else:
        raise AssertionError("Expected ambiguous screen lookup to fail clearly")
    assert len(get_test_cases_by_screen(cases, " USERS ", " admin ")) == 1


def test_analyzer_object_exposes_grouping_helpers():
    cases = [make_case(2, "Create a valid user account", "Users", "Admin")]
    analyzer = CaseAnalyzer(cases)
    assert analyzer.get_all_modules() == ("Admin",)
    assert len(analyzer.get_all_screens()) == 1
    assert analyzer.get_test_cases_by_module("admin") == tuple(cases)
    assert analyzer.get_test_cases_by_screen("Users", "Admin") == tuple(cases)
    assert analyzer.analyze().total_test_cases == 1


def test_screen_statistics_include_valid_incomplete_and_low_count_details():
    cases = [
        make_case(2, "Create a user with valid details", "Users", status=ValidationStatus.VALID),
        make_case(3, None, "Users", status=ValidationStatus.INCOMPLETE),
    ]
    stats = generate_screen_wise_statistics(cases, minimum_scenarios_per_screen=3)[0]
    assert stats.total_test_cases == 2
    assert stats.valid_test_cases == 1
    assert stats.incomplete_test_cases == 1
    assert stats.has_very_few_scenarios is True
    assert stats.test_cases == tuple(cases)


def test_incomplete_detector_flags_missing_and_vague_details_with_traceability():
    cases = [
        make_case(5, None, None, None, priority=None),
        make_case(6, "Refresh button"),
    ]
    findings = detect_incomplete_cases(cases)

    by_row = {}
    for finding in findings:
        by_row.setdefault(finding.test_case_reference.original_row_number, []).append(finding)
    first = by_row[5]
    assert {finding.issue_code for finding in first} >= {"missing_scenario", "missing_screen"}
    assert "missing_priority" not in {finding.issue_code for finding in first}
    assert next(f.severity for f in first if f.issue_code == "missing_scenario") is AnalysisSeverity.CRITICAL
    assert "source record" in next(f.reason for f in first if f.issue_code == "missing_screen")
    assert any(f.issue_code == "vague_scenario" for f in by_row[6])
    assert all(f.test_case_reference.source_filename == "synthetic.xlsx" for f in findings)


def test_optional_steps_and_expected_columns_absent_do_not_create_incomplete_findings():
    case = make_case(2, "Create a user using a valid email", include_steps_column=False, include_expected_column=False)
    assert detect_incomplete_cases([case]) == ()


def test_present_but_empty_steps_and_expected_results_are_flagged():
    case = make_case(2, "Create a user using a valid email", include_steps_column=True, include_expected_column=True)
    findings = detect_incomplete_cases([case])
    codes = {finding.issue_code for finding in findings}
    assert {"missing_test_steps", "missing_expected_result", "insufficient_automation_information"} <= codes
    assert all(finding.reason for finding in findings)


def test_incomplete_severity_and_optional_column_information_are_configurable():
    case = make_case(2, "Create a user using a valid email")
    rules = IncompleteCaseRules(
        report_absent_optional_fields=True,
        severity_by_issue=(("optional_column_absent", AnalysisSeverity.INFORMATION),),
    )
    findings = detect_incomplete_cases([case], rules)
    absent = [finding for finding in findings if finding.issue_code == "optional_column_absent"]
    assert len(absent) == 2
    assert all(finding.severity is AnalysisSeverity.INFORMATION for finding in absent)
    assert all("no completeness judgment" in finding.reason for finding in absent)


def test_incomplete_checks_can_be_enabled_or_disabled_by_configuration():
    case = make_case(9, None, None, None, priority=None)
    rules = IncompleteCaseRules(enabled_checks=frozenset({"missing_scenario"}))
    findings = detect_incomplete_cases([case], rules)
    assert [finding.issue_code for finding in findings] == ["missing_scenario"]


def test_exact_case_punctuation_and_whitespace_matches_are_exact_duplicates():
    cases = [
        make_case(2, "Create a valid user account!"),
        make_case(3, " create a VALID user account "),
    ]
    result = detect_potential_duplicates(cases)
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.match_category is DuplicateMatchCategory.EXACT_DUPLICATE
    assert finding.similarity_score == 1.0
    assert finding.first_test_case_reference.original_row_number == 2
    assert finding.second_test_case_reference.original_test_case_id == "TC-3"
    assert finding.review_status == "Requires human review"


def test_similar_scenarios_are_potential_overlap_and_threshold_is_configurable():
    cases = [
        make_case(2, "Create a new user with a valid email address"),
        make_case(3, "Create new user using valid email address details"),
    ]
    contrast = [
        make_case(2, "Create a new user with a valid email address"),
        make_case(3, "Create a new user with an invalid email address"),
    ]
    assert detect_potential_duplicates(contrast).findings == ()
    result = detect_potential_duplicates(cases)
    assert len(result.findings) == 1
    assert result.findings[0].match_category in {
        DuplicateMatchCategory.VERY_SIMILAR, DuplicateMatchCategory.POTENTIAL_OVERLAP
    }
    strict = detect_potential_duplicates(cases, DuplicateRules(very_similar_threshold=0.99, potential_overlap_threshold=0.95))
    assert strict.findings == ()


def test_cross_screen_duplicates_are_opt_in():
    cases = [
        make_case(2, "Create a valid user account", "Users"),
        make_case(3, "Create a valid user account", "Accounts"),
    ]
    assert detect_potential_duplicates(cases).findings == ()
    cross_screen = detect_potential_duplicates(cases, DuplicateRules(compare_across_screens=True))
    assert len(cross_screen.findings) == 1
    assert cross_screen.findings[0].screen_names == ("Users", "Accounts")


def test_same_screen_duplicate_comparison_isolated_by_module():
    cases = [
        make_case(2, "Create a valid user account", "Users", "Identity"),
        make_case(3, "Create a valid user account", "Users", "Support"),
    ]
    assert detect_potential_duplicates(cases).findings == ()


def test_generic_phrases_do_not_create_duplicate_evidence():
    cases = [make_case(2, "Test case"), make_case(3, "test   CASE!")]
    assert detect_potential_duplicates(cases).findings == ()


def test_coverage_rules_classify_all_contextual_statuses_and_preserve_refs():
    rule = CoverageCategoryRule(
        category="Boundary checks",
        evidence_keywords=("boundary",),
        applicability_keywords=("form",),
        possible_evidence_keywords=("limit",),
    )
    screens = generate_screen_wise_statistics([
        make_case(2, "Verify boundary values in account form", "Account Form"),
        make_case(3, "Verify input limit", "User Form"),
        make_case(4, "Create account", "Profile Form"),
        make_case(5, "Review audit entries", "Audit History"),
        make_case(6, "Review account records", None),
    ])
    findings = analyze_coverage(screens, CoverageRules((rule,)))
    statuses = {finding.screen_name: finding.status for finding in findings}
    assert statuses["Account Form"] is CoverageStatus.COVERED
    assert statuses["User Form"] is CoverageStatus.POSSIBLY_COVERED
    assert statuses["Profile Form"] is CoverageStatus.NOT_EVIDENT
    assert statuses["Audit History"] is CoverageStatus.NOT_APPLICABLE
    assert statuses[None] is CoverageStatus.NEEDS_REVIEW
    assert findings[0].matching_test_case_references[0].original_row_number == 2
    assert findings[2].manual_verification_required is True
    assert "potential gap" in findings[2].explanation


def test_screen_context_keeps_unrelated_coverage_categories_not_applicable():
    screens = generate_screen_wise_statistics([make_case(2, "View audit records", "Audit History")])
    findings = analyze_coverage(screens)
    search = next(f for f in findings if f.coverage_category == "Search")
    assert search.status is CoverageStatus.NOT_APPLICABLE
    assert search.manual_verification_required is False
    positive = next(f for f in findings if f.coverage_category == "Positive scenarios")
    assert positive.status is CoverageStatus.NOT_APPLICABLE


def test_custom_coverage_rules_can_mark_category_not_applicable():
    rule = CoverageCategoryRule("External sync", ("synchronize",), ("integration", "sync"))
    screen = generate_screen_wise_statistics([make_case(2, "View profile", "Profile")])
    result = analyze_coverage(screen, CoverageRules((rule,)))
    assert result[0].status is CoverageStatus.NOT_APPLICABLE


def test_analysis_result_contains_structured_reports_and_original_traceability():
    case = make_case(27, "  Create a valid user account  ", " Users ", " Admin ")
    result = analyze_test_cases([case], AnalysisConfig())
    assert result.total_test_cases == 1
    assert result.screen_analyses[0].screen_name == "Users"
    assert result.screen_analyses[0].module_name == "Admin"
    reference = result.coverage_report[0].matching_test_case_references
    assert reference == () or all(item.source_filename == "synthetic.xlsx" for item in reference)
    assert result.to_dict()["total_test_cases"] == 1


def test_structured_analysis_output_serializes_source_dates_and_missing_numeric_values():
    case = make_case(29, "Create a valid user account")
    case = replace(case, original_data={**case.original_data, "Created": datetime(2025, 1, 2), "Count": float("nan")})
    serialized = json.dumps(analyze_test_cases([case]).to_dict())
    assert "2025-01-02T00:00:00" in serialized
    assert "\"Count\": null" in serialized


def test_analysis_counts_vague_case_as_incomplete_not_valid():
    result = analyze_test_cases([make_case(28, "Refresh button", "Users", "Admin")])
    screen = result.screen_analyses[0]
    assert screen.valid_test_cases == 0
    assert screen.incomplete_test_cases == 1
    assert result.module_statistics[0].incomplete_test_cases == 1


def test_empty_dataset_produces_empty_structured_result():
    result = analyze_test_cases([])
    assert result.total_test_cases == 0
    assert result.screen_analyses == ()
    assert result.module_statistics == ()
    assert result.incomplete_case_report == ()
    assert result.duplicate_report == ()
    assert result.coverage_report == ()


def test_large_dataset_uses_bounded_candidate_generation():
    cases = [make_case(index + 2, f"Create account record {index:05d}", "Accounts") for index in range(2500)]
    start = perf_counter()
    result = analyze_test_cases(cases)
    elapsed = perf_counter() - start
    assert result.total_test_cases == 2500
    assert len(result.screen_analyses) == 1
    assert result.duplicate_report == ()
    assert result.duplicate_candidate_limit_reached is False
    assert elapsed < 10


def test_duplicate_candidate_budget_is_enforced_and_reported():
    cases = [make_case(2, f"Create a user account with valid email option {index}") for index in range(6)]
    result = detect_potential_duplicates(cases, DuplicateRules(maximum_candidate_pairs=1))
    assert result.candidate_limit_reached is True


def test_similarity_rule_configuration_rejects_invalid_thresholds():
    try:
        DuplicateRules(very_similar_threshold=0.5, potential_overlap_threshold=0.8)
    except ValueError as exc:
        assert "thresholds" in str(exc)
    else:
        raise AssertionError("Invalid threshold order should be rejected")
