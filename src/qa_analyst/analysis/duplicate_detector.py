"""Efficient rule-based detection of possible duplicate or overlapping cases."""

from collections import defaultdict
from difflib import SequenceMatcher
from itertools import combinations
import math
import re
from typing import Iterable

from src.qa_analyst.analysis.results import (
    DuplicateDetectionResult,
    DuplicateFinding,
    DuplicateMatchCategory,
)
from src.qa_analyst.analysis.rules import DuplicateRules
from src.qa_analyst.analysis.text_utils import (
    case_reference,
    normalize_group_label,
    normalize_scenario_text,
    original_field_text,
)
from src.qa_analyst.models.imported_case import ImportedTestCase


def _content_tokens(text: str, rules: DuplicateRules) -> tuple[str, ...]:
    return tuple(token for token in re.findall(r"[^\W_]+", text, flags=re.UNICODE) if token not in rules.stop_words)


def _is_generic(text: str, rules: DuplicateRules) -> bool:
    normalized = normalize_scenario_text(text)
    generic = {normalize_scenario_text(phrase) for phrase in rules.generic_phrases}
    return not normalized or normalized in generic


def _partition_key(case: ImportedTestCase, rules: DuplicateRules) -> tuple[str, str]:
    module = normalize_group_label(case.module)
    if rules.compare_across_screens:
        return ("all-modules", "all-screens")
    screen = normalize_group_label(case.screen_name)
    return module, screen


def _similarity(first: tuple[str, ...], second: tuple[str, ...]) -> float:
    first_text = " ".join(first)
    second_text = " ".join(second)
    sequence_score = SequenceMatcher(None, first_text, second_text, autojunk=False).ratio()
    first_set, second_set = set(first), set(second)
    union = first_set | second_set
    token_score = len(first_set & second_set) / len(union) if union else 0.0
    return 0.65 * sequence_score + 0.35 * token_score


def _make_finding(
    first: ImportedTestCase,
    second: ImportedTestCase,
    score: float,
    category: DuplicateMatchCategory,
    explanation: str,
) -> DuplicateFinding:
    return DuplicateFinding(
        first_test_case_reference=case_reference(first),
        second_test_case_reference=case_reference(second),
        similarity_score=round(score, 4),
        match_category=category,
        screen_names=(original_field_text(first, "screen_name"), original_field_text(second, "screen_name")),
        explanation=explanation,
        review_recommendation=(
            "Compare preconditions, steps, expected results, and test data before deciding whether coverage overlaps. "
            "No test case was removed or changed."
        ),
    )


def _pairs_from_partition(
    items: list[tuple[int, ImportedTestCase, str, tuple[str, ...]]],
    rules: DuplicateRules,
    pair_budget: int,
) -> tuple[list[tuple[int, int]], int, bool]:
    """Build candidate pairs from shared, sufficiently uncommon content tokens."""
    token_postings: dict[str, list[int]] = defaultdict(list)
    for position, (_source_index, _case, _normalized, tokens) in enumerate(items):
        for token in set(tokens):
            token_postings[token].append(position)

    frequency_limit = max(20, math.ceil(len(items) * rules.maximum_token_frequency_ratio))
    pairs: set[tuple[int, int]] = set()
    truncated = False
    for _token, positions in sorted(token_postings.items(), key=lambda entry: (len(entry[1]), entry[0])):
        if len(positions) > frequency_limit:
            continue
        for left, right in combinations(positions, 2):
            pair = (left, right)
            if pair in pairs:
                continue
            if len(pairs) >= pair_budget:
                truncated = True
                break
            pairs.add(pair)
        if truncated:
            break
    return sorted(pairs), len(pairs), truncated


def detect_potential_duplicates(
    cases: Iterable[ImportedTestCase], rules: DuplicateRules | None = None
) -> DuplicateDetectionResult:
    """Return exact, very similar, and possible-overlap findings.

    Default comparisons are isolated by normalized module and screen. Optional
    cross-screen mode broadens candidate generation, while still using a bounded
    inverted index rather than comparing every record pair.
    """
    configured = rules or DuplicateRules()
    partitions: dict[tuple[str, str], list[tuple[int, ImportedTestCase, str, tuple[str, ...]]]] = defaultdict(list)
    for source_index, case in enumerate(cases):
        if not case.test_scenario or not case.test_scenario.strip():
            continue
        if not configured.compare_across_screens and not normalize_group_label(case.screen_name):
            continue
        normalized = normalize_scenario_text(case.test_scenario)
        if not normalized or _is_generic(case.test_scenario, configured):
            continue
        tokens = _content_tokens(normalized, configured)
        partitions[_partition_key(case, configured)].append((source_index, case, normalized, tokens))

    findings: list[DuplicateFinding] = []
    candidate_pairs_examined = 0
    candidate_limit_reached = False

    for partition_items in partitions.values():
        # Exact matches are indexed and represented by one leader plus each
        # subsequent match, avoiding quadratic output for large repeated groups.
        exact_groups: dict[str, list[tuple[int, ImportedTestCase, str, tuple[str, ...]]]] = defaultdict(list)
        for item in partition_items:
            exact_groups[item[2]].append(item)
        exact_member_indexes: set[int] = set()
        for group in exact_groups.values():
            if len(group) < 2:
                continue
            leader = group[0]
            for item in group[1:]:
                exact_member_indexes.add(item[0])
                findings.append(_make_finding(
                    leader[1], item[1], 1.0, DuplicateMatchCategory.EXACT_DUPLICATE,
                    "Scenario text matches after case, whitespace, and punctuation normalization.",
                ))

        items = [item for item in partition_items if item[0] not in exact_member_indexes]
        # Keep one representative of each exact-normalized description. Exact
        # groups were already reported above, so redundant comparisons add no value.
        unique_items: list[tuple[int, ImportedTestCase, str, tuple[str, ...]]] = []
        seen_descriptions: set[str] = set()
        for item in items:
            if item[2] not in seen_descriptions:
                seen_descriptions.add(item[2])
                unique_items.append(item)

        remaining_budget = max(0, configured.maximum_candidate_pairs - candidate_pairs_examined)
        candidate_pairs, examined, truncated = _pairs_from_partition(unique_items, configured, remaining_budget)
        candidate_pairs_examined += examined
        candidate_limit_reached = candidate_limit_reached or truncated
        for left, right in candidate_pairs:
            first = unique_items[left]
            second = unique_items[right]
            shared_content = set(first[3]) & set(second[3])
            if len(shared_content) < configured.minimum_shared_content_tokens:
                continue
            score = _similarity(first[3], second[3])
            if score >= configured.very_similar_threshold:
                category = DuplicateMatchCategory.VERY_SIMILAR
            elif score >= configured.potential_overlap_threshold:
                category = DuplicateMatchCategory.POTENTIAL_OVERLAP
            else:
                continue
            findings.append(_make_finding(
                first[1], second[1], score, category,
                f"Descriptions share {len(shared_content)} substantive terms and have a combined sequence/token similarity of {score:.0%}; review the case details to confirm overlap.",
            ))

    findings.sort(key=lambda finding: (
        finding.first_test_case_reference.source_filename,
        finding.first_test_case_reference.worksheet_name,
        finding.first_test_case_reference.original_row_number,
        finding.second_test_case_reference.source_filename,
        finding.second_test_case_reference.original_row_number,
    ))
    return DuplicateDetectionResult(
        findings=tuple(findings),
        candidate_pairs_examined=candidate_pairs_examined,
        candidate_limit_reached=candidate_limit_reached,
    )
