"""Grouping, statistics, and orchestration for offline case analysis."""

from collections import OrderedDict, defaultdict
from dataclasses import replace
from typing import Iterable

from src.qa_analyst.analysis.coverage_analyzer import analyze_coverage
from src.qa_analyst.analysis.duplicate_detector import detect_potential_duplicates
from src.qa_analyst.analysis.incomplete_case_detector import detect_incomplete_cases
from src.qa_analyst.analysis.results import (
    AnalysisResult,
    AnalysisSeverity,
    CoverageStatus,
    ModuleStatistics,
    ScreenAnalysis,
    ScreenKey,
    ScreenStatistics,
)
from src.qa_analyst.analysis.rules import AnalysisConfig
from src.qa_analyst.analysis.text_utils import case_reference, normalize_group_label, source_field_value
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus


UNSPECIFIED_MODULE = "(Unspecified module)"
UNSPECIFIED_SCREEN = "(Unspecified screen)"
_UNSET = object()


class AmbiguousScreenError(ValueError):
    """Raised when a screen name appears in more than one module."""


def _original_label(case: ImportedTestCase, field_name: str) -> str | None:
    value = source_field_value(case, field_name)
    if value is None or not str(value).strip():
        return None
    return str(value)


def _display_label(value: str | None, missing_label: str) -> str:
    return value.strip() if value and value.strip() else missing_label


def _unique_original_labels(cases: Iterable[ImportedTestCase], field_name: str) -> tuple[str, ...]:
    values: OrderedDict[str, None] = OrderedDict()
    for case in cases:
        value = _original_label(case, field_name)
        if value:
            values.setdefault(value, None)
    return tuple(values)


def _grouped_by_screen(cases: Iterable[ImportedTestCase]) -> OrderedDict[ScreenKey, list[ImportedTestCase]]:
    groups: OrderedDict[ScreenKey, list[ImportedTestCase]] = OrderedDict()
    for case in cases:
        module_key = normalize_group_label(case.module)
        screen_key = normalize_group_label(case.screen_name)
        key = ScreenKey(module=module_key, screen=screen_key)
        groups.setdefault(key, []).append(case)
    return groups


def generate_screen_wise_statistics(
    cases: Iterable[ImportedTestCase], minimum_scenarios_per_screen: int = 2
) -> tuple[ScreenStatistics, ...]:
    """Return deterministic statistics grouped by exact-normalized module+screen."""
    if minimum_scenarios_per_screen < 1:
        raise ValueError("minimum_scenarios_per_screen must be at least 1.")
    output: list[ScreenStatistics] = []
    for key, grouped_cases in _grouped_by_screen(cases).items():
        case_tuple = tuple(grouped_cases)
        original_screens = _unique_original_labels(case_tuple, "screen_name")
        original_modules = _unique_original_labels(case_tuple, "module")
        screen_name = _display_label(original_screens[0] if original_screens else None, UNSPECIFIED_SCREEN)
        module_name = _display_label(original_modules[0] if original_modules else None, UNSPECIFIED_MODULE)
        valid_count = sum(case.validation_status == ValidationStatus.VALID for case in case_tuple)
        incomplete_count = sum(case.validation_status == ValidationStatus.INCOMPLETE for case in case_tuple)
        output.append(ScreenStatistics(
            screen_key=key,
            screen_name=screen_name,
            module_name=module_name,
            original_screen_names=original_screens,
            original_module_names=original_modules,
            total_test_cases=len(case_tuple),
            valid_test_cases=valid_count,
            incomplete_test_cases=incomplete_count,
            has_very_few_scenarios=len(case_tuple) < minimum_scenarios_per_screen,
            test_cases=case_tuple,
        ))
    return tuple(output)


def generate_module_wise_statistics(cases: Iterable[ImportedTestCase]) -> tuple[ModuleStatistics, ...]:
    """Return counts and records for each exact-normalized module label."""
    module_groups: OrderedDict[str, list[ImportedTestCase]] = OrderedDict()
    for case in cases:
        key = normalize_group_label(case.module)
        module_groups.setdefault(key, []).append(case)
    output: list[ModuleStatistics] = []
    for key, grouped_cases in module_groups.items():
        case_tuple = tuple(grouped_cases)
        original_modules = _unique_original_labels(case_tuple, "module")
        module_name = _display_label(original_modules[0] if original_modules else None, UNSPECIFIED_MODULE)
        screen_keys = {normalize_group_label(case.screen_name) for case in case_tuple}
        output.append(ModuleStatistics(
            normalized_module_name=key,
            module_name=module_name,
            original_module_names=original_modules,
            total_test_cases=len(case_tuple),
            screen_count=len(screen_keys),
            valid_test_cases=sum(case.validation_status == ValidationStatus.VALID for case in case_tuple),
            incomplete_test_cases=sum(case.validation_status == ValidationStatus.INCOMPLETE for case in case_tuple),
            test_cases=case_tuple,
        ))
    return tuple(output)


def get_all_modules(cases: Iterable[ImportedTestCase]) -> tuple[str, ...]:
    """List distinct module groups, including the explicit missing-value group."""
    return tuple(stat.module_name for stat in generate_module_wise_statistics(cases))


def get_all_screens(cases: Iterable[ImportedTestCase]) -> tuple[ScreenKey, ...]:
    """List all exact-normalized screen identities, including missing screens."""
    return tuple(stat.screen_key for stat in generate_screen_wise_statistics(cases))


def get_test_cases_by_screen(
    cases: Iterable[ImportedTestCase],
    screen_name: str | None,
    module_name: str | None | object = _UNSET,
) -> tuple[ImportedTestCase, ...]:
    """Return cases for one screen; require module context if the name is ambiguous."""
    screen_key = normalize_group_label(screen_name)
    module_filter = _UNSET if module_name is _UNSET else normalize_group_label(module_name)
    matches = [
        stat for stat in generate_screen_wise_statistics(cases)
        if stat.screen_key.screen == screen_key
        and (module_filter is _UNSET or stat.screen_key.module == module_filter)
    ]
    if len(matches) > 1:
        module_names = ", ".join(stat.module_name for stat in matches)
        raise AmbiguousScreenError(f"Screen '{screen_name}' occurs in multiple modules ({module_names}); supply module_name.")
    return matches[0].test_cases if matches else ()


def get_test_cases_by_module(
    cases: Iterable[ImportedTestCase], module_name: str | None
) -> tuple[ImportedTestCase, ...]:
    """Return cases for an exact-normalized module name."""
    key = normalize_group_label(module_name)
    for stat in generate_module_wise_statistics(cases):
        if stat.normalized_module_name == key:
            return stat.test_cases
    return ()


class TestCaseAnalyzer:
    """Convenience interface over imported test cases and rule configuration."""

    __test__ = False  # Avoid pytest treating this public class as a test case.

    def __init__(self, cases: Iterable[ImportedTestCase], config: AnalysisConfig | None = None):
        self.cases = tuple(cases)
        self.config = config or AnalysisConfig()

    def get_all_modules(self) -> tuple[str, ...]:
        return get_all_modules(self.cases)

    def get_all_screens(self) -> tuple[ScreenKey, ...]:
        return get_all_screens(self.cases)

    def get_test_cases_by_screen(
        self, screen_name: str | None, module_name: str | None | object = _UNSET
    ) -> tuple[ImportedTestCase, ...]:
        return get_test_cases_by_screen(self.cases, screen_name, module_name)

    def get_test_cases_by_module(self, module_name: str | None) -> tuple[ImportedTestCase, ...]:
        return get_test_cases_by_module(self.cases, module_name)

    def generate_screen_wise_statistics(self) -> tuple[ScreenStatistics, ...]:
        return generate_screen_wise_statistics(self.cases, self.config.minimum_scenarios_per_screen)

    def generate_module_wise_statistics(self) -> tuple[ModuleStatistics, ...]:
        return generate_module_wise_statistics(self.cases)

    def analyze(self) -> AnalysisResult:
        """Run all configured rule-based analysis components."""
        return analyze_test_cases(self.cases, self.config)


def analyze_test_cases(cases: Iterable[ImportedTestCase], config: AnalysisConfig | None = None) -> AnalysisResult:
    """Run grouping, incompleteness, duplicate, and contextual coverage analysis."""
    configured = config or AnalysisConfig()
    case_list = tuple(cases)
    screen_statistics = generate_screen_wise_statistics(case_list, configured.minimum_scenarios_per_screen)
    module_statistics = generate_module_wise_statistics(case_list)
    incomplete_findings = detect_incomplete_cases(case_list, configured.incomplete)
    duplicate_result = detect_potential_duplicates(case_list, configured.duplicates)
    coverage_findings = analyze_coverage(screen_statistics, configured.coverage)

    incomplete_case_keys = {
        finding.test_case_reference.key
        for finding in incomplete_findings
        if finding.severity in (AnalysisSeverity.CRITICAL, AnalysisSeverity.WARNING)
    }
    module_statistics = tuple(
        replace(
            stat,
            valid_test_cases=sum(
                case.validation_status == ValidationStatus.VALID
                and case_reference(case).key not in incomplete_case_keys
                for case in stat.test_cases
            ),
            incomplete_test_cases=sum(
                case.validation_status == ValidationStatus.INCOMPLETE
                or case_reference(case).key in incomplete_case_keys
                for case in stat.test_cases
            ),
        )
        for stat in module_statistics
    )
    duplicate_count_by_screen: dict[ScreenKey, int] = defaultdict(int)
    screen_key_by_reference = {
        case_reference(case).key: stat.screen_key
        for stat in screen_statistics
        for case in stat.test_cases
    }
    for finding in duplicate_result.findings:
        touched_screens = {
            screen_key_by_reference.get(finding.first_test_case_reference.key),
            screen_key_by_reference.get(finding.second_test_case_reference.key),
        }
        for screen_key in touched_screens:
            if screen_key is not None:
                duplicate_count_by_screen[screen_key] += 1

    screen_analyses: list[ScreenAnalysis] = []
    screen_key_by_labels = {
        (stat.module_name, stat.screen_name): stat.screen_key
        for stat in screen_statistics
    }
    coverage_summary_by_screen: dict[ScreenKey, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for finding in coverage_findings:
        display_screen = finding.screen_name or UNSPECIFIED_SCREEN
        screen_key = screen_key_by_labels.get((finding.module_name or UNSPECIFIED_MODULE, display_screen))
        if screen_key is not None:
            coverage_summary_by_screen[screen_key][finding.status.value] += 1

    for stat in screen_statistics:
        stat_cases = tuple(stat.test_cases)
        incomplete_count = sum(
            case.validation_status == ValidationStatus.INCOMPLETE or case_reference(case).key in incomplete_case_keys
            for case in stat_cases
        )
        screen_analyses.append(ScreenAnalysis(
            screen_name=stat.screen_name,
            module_name=stat.module_name,
            total_test_cases=stat.total_test_cases,
            valid_test_cases=sum(
                case.validation_status == ValidationStatus.VALID
                and case_reference(case).key not in incomplete_case_keys
                for case in stat_cases
            ),
            incomplete_test_cases=incomplete_count,
            potential_duplicates=duplicate_count_by_screen.get(stat.screen_key, 0),
            coverage_summary=dict(coverage_summary_by_screen.get(stat.screen_key, {})),
            test_cases=stat_cases,
        ))

    return AnalysisResult(
        total_test_cases=len(case_list),
        screen_analyses=tuple(screen_analyses),
        module_statistics=module_statistics,
        incomplete_case_report=incomplete_findings,
        duplicate_report=duplicate_result.findings,
        coverage_report=coverage_findings,
        duplicate_candidate_limit_reached=duplicate_result.candidate_limit_reached,
    )
