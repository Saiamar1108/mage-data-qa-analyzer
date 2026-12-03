"""Review-only organisation of imported test cases.

Everything here is derived from imported rows and never changes them:

* screen-name consolidation *suggestions* (never applied automatically),
* rule-based scenario categories inside each screen, with optional,
  constrained Gemini help for rows the rules cannot categorise,
* proposed consistent scenario titles shown beside the original,
* duplicate classification over titles, steps and expected results,
* priority interpretation (``P`` = mandatory, blank = optional).

Every output carries the source filename, worksheet and Excel row.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from enum import Enum
import hashlib
import json
import re
from typing import Any, Iterable, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.qa_analyst.analysis.duplicate_detector import (
    _canonical_token,
    _content_tokens,
    _contrasting_terms,
    _similarity,
    _substituted_terms,
)
from src.qa_analyst.analysis.results import AnalysisResult, CaseReference, DuplicateMatchCategory
from src.qa_analyst.analysis.rules import DuplicateRules
from src.qa_analyst.analysis.text_utils import case_reference, normalize_group_label, normalize_scenario_text
from src.qa_analyst.models.imported_case import ImportedTestCase


NO_SCREEN_LABEL = "(No screen name)"
UNCATEGORISED = "Uncategorised (needs review)"
MANDATORY = "Mandatory"
OPTIONAL = "Optional"

RowKey = tuple[str, str, int]


# --------------------------------------------------------------------------- priority

def priority_class(value: str | None) -> str:
    """``P`` (any case, trimmed) is mandatory; blank is optional; others kept as-is."""
    text = (value or "").strip()
    if not text:
        return OPTIONAL
    if text.casefold() == "p":
        return MANDATORY
    return text


# --------------------------------------------------------------------------- screens

_SCREEN_FILLER = frozenset({
    "screen", "screens", "page", "pages", "module", "modules", "tab", "tabs", "section",
    "management", "manage", "details", "detail", "list", "listing", "settings", "setup",
})


def screen_similarity_key(label: str | None) -> str:
    """Fold case, spacing, separators, plurals and generic words (e.g. 'Management')."""
    text = re.sub(r"[^0-9a-z]+", " ", (label or "").casefold())
    words = []
    for word in text.split():
        if word in _SCREEN_FILLER:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return " ".join(words) or " ".join(text.split())


@dataclass(frozen=True)
class ScreenConsolidationSuggestion:
    """Distinct screen labels that probably name one screen; needs approval."""

    suggestion_id: str
    proposed_name: str
    variants: tuple[tuple[str, int], ...]
    reason: str


def suggest_screen_consolidation(cases: Iterable[ImportedTestCase]) -> tuple[ScreenConsolidationSuggestion, ...]:
    counts: dict[str, dict[str, int]] = {}
    display: dict[str, str] = {}
    for case in cases:
        label = " ".join((case.screen_name or "").split())
        if not label:
            continue
        group = normalize_group_label(label)
        display.setdefault(group, label)
        bucket = counts.setdefault(screen_similarity_key(label), {})
        bucket[group] = bucket.get(group, 0) + 1
    suggestions = []
    for key, groups in sorted(counts.items()):
        if len(groups) < 2:
            continue
        variants = tuple(sorted(((display[g], n) for g, n in groups.items()), key=lambda item: (-item[1], item[0])))
        suggestions.append(ScreenConsolidationSuggestion(
            suggestion_id=_stable_id("screen", *sorted(groups)),
            proposed_name=variants[0][0],
            variants=variants,
            reason=(
                f"Names match after ignoring case, spacing, separators, plurals and generic words "
                f"(compared as '{key}'). Merge only if they are the same screen."
            ),
        ))
    return tuple(suggestions)


def screen_group_key(label: str | None, approved_merges: Iterable[ScreenConsolidationSuggestion] = ()) -> str:
    """Display grouping key: normalised label, or the approved merge target."""
    group = normalize_group_label(label)
    for suggestion in approved_merges:
        if group in {normalize_group_label(name) for name, _ in suggestion.variants}:
            return normalize_group_label(suggestion.proposed_name)
    return group


# --------------------------------------------------------------------------- categories

_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Validation & Negative", (
        "invalid", "incorrect", "wrong", "error", "errors", "mandatory", "required", "validation",
        "validate", "validations", "blank", "empty", "without", "negative", "special character",
        "special characters", "maximum", "minimum", "max", "min", "length", "limit", "exceed",
        "exceeds", "not allowed", "duplicate", "already exists",
    )),
    ("Authentication", ("login", "log in", "logout", "log out", "sign in", "sign out", "password", "session", "authentication")),
    ("Deletion", ("delete", "deleted", "deletion", "remove", "removed", "removal", "purge")),
    ("Editing", ("edit", "edited", "editing", "update", "updated", "updation", "modify", "modified", "change", "rename")),
    ("Creation", ("create", "created", "creation", "add", "added", "adding", "new", "register", "insert")),
    ("Permissions & Access", ("role", "roles", "permission", "permissions", "access", "privilege", "privileges", "authorization", "authorisation", "rights", "assign")),
    ("Import & Export", ("import", "export", "upload", "download", "file", "files", "csv", "excel")),
    ("Search, Filter & Sort", ("search", "filter", "filters", "sort", "sorting", "pagination", "find")),
    ("Status & Enable/Disable", ("enable", "enabled", "disable", "disabled", "status", "activate", "deactivate", "lock", "unlock", "toggle", "freeze", "license", "licence")),
    ("Viewing & Display", ("view", "display", "displayed", "displays", "visible", "show", "shows", "shown", "list", "details", "colour", "color", "timestamp", "date")),
    ("Navigation & UI", ("button", "tab", "page", "navigate", "navigation", "click", "header", "dropdown", "link", "icon", "popup", "wizard", "next", "previous", "menu")),
)
SCENARIO_CATEGORIES: tuple[str, ...] = tuple(name for name, _ in _CATEGORY_RULES)
_CATEGORY_PATTERNS = tuple(
    (name, tuple((term, re.compile(rf"(?<![0-9a-z]){re.escape(term)}(?![0-9a-z])")) for term in terms))
    for name, terms in _CATEGORY_RULES
)


@dataclass(frozen=True)
class ScenarioCategory:
    """Category assigned to one source row, with the evidence used."""

    reference: CaseReference
    category: str
    matched_terms: tuple[str, ...]
    evidence_field: str
    source: str = "Rule"


def _matches(text: str) -> list[tuple[str, tuple[str, ...]]]:
    lowered = text.casefold()
    found = []
    for name, patterns in _CATEGORY_PATTERNS:
        terms = tuple(term for term, pattern in patterns if pattern.search(lowered))
        if terms:
            found.append((name, terms))
    return found


def categorise_case(case: ImportedTestCase) -> ScenarioCategory:
    """Title evidence wins; steps/expected results are used when the title is silent."""
    for label, text in (
        ("Test scenario", case.test_scenario),
        ("Test steps / expected result", " ".join(filter(None, (case.test_steps, case.expected_result)))),
    ):
        found = _matches(text or "")
        if found:
            name, terms = found[0]  # rule order is precedence order
            return ScenarioCategory(case_reference(case), name, terms, label)
    return ScenarioCategory(case_reference(case), UNCATEGORISED, (), "")


class CategoryProvider(Protocol):
    def generate_structured(self, prompt: str, response_schema: type[BaseModel]) -> str: ...


class _CategoryChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: int = Field(ge=1)
    category: str


class _CategoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignments: list[_CategoryChoice]


def assist_categories_with_provider(
    cases: Iterable[ImportedTestCase],
    categories: tuple[ScenarioCategory, ...],
    provider: CategoryProvider,
    *,
    batch_size: int = 40,
    max_requests: int = 10,
) -> tuple[tuple[ScenarioCategory, ...], int]:
    """Ask the provider to place uncategorised rows into the *fixed* category list.

    The model may only choose an existing category or leave the row
    uncategorised. Unknown rows/categories are discarded. Provider failures
    leave the rule-based result unchanged. Returns (categories, accepted count).
    """
    by_key = {(c.source_filename, c.worksheet_name, c.source_row_number): c for c in cases}
    pending = [item for item in categories if item.category == UNCATEGORISED]
    updated = {_ref_key(item.reference): item for item in categories}
    accepted = 0
    for start in range(0, min(len(pending), batch_size * max_requests), batch_size):
        batch = pending[start:start + batch_size]
        request = [{
            "row": item.reference.original_row_number,
            "screen": by_key[_ref_key(item.reference)].screen_name or "",
            "scenario": item.reference.original_scenario or "",
        } for item in batch]
        prompt = (
            "Classify each test scenario into exactly one of these categories, or "
            f"'{UNCATEGORISED}' if none clearly applies. Do not invent categories.\n"
            f"Categories: {json.dumps(list(SCENARIO_CATEGORIES))}\n"
            f"Scenarios (JSON): {json.dumps(request, ensure_ascii=False)}"
        )
        try:
            response = _CategoryResponse.model_validate_json(provider.generate_structured(prompt, _CategoryResponse))
        except (ValidationError, ValueError, RuntimeError, OSError, TypeError):
            continue
        rows = {item.reference.original_row_number: item for item in batch}
        for choice in response.assignments:
            item = rows.get(choice.row)
            if item is None or choice.category not in SCENARIO_CATEGORIES:
                continue
            updated[_ref_key(item.reference)] = replace(
                item, category=choice.category, source="Gemini suggestion (needs review)",
                evidence_field="Semantic classification",
            )
            accepted += 1
    return tuple(updated[_ref_key(item.reference)] for item in categories), accepted


# --------------------------------------------------------------------------- titles

_LIST_MARKER = re.compile(r"^\s*(?:[-–—*•]+|\(?\d{1,3}[.)]|\(?[ivxlc]{1,6}\)|[a-z]\))\s*", re.IGNORECASE)


@dataclass(frozen=True)
class TitleSuggestion:
    """A proposed consistent title; the original record is never changed."""

    suggestion_id: str
    reference: CaseReference
    original_title: str
    proposed_title: str
    changes: tuple[str, ...]


def propose_title(original: str) -> tuple[str, tuple[str, ...]]:
    """Formatting-only proposal: markers, spacing, punctuation, first capital."""
    changes: list[str] = []
    text = " ".join(original.replace(" ", " ").split())
    if text != original:
        changes.append("normalised whitespace")
    stripped = text
    while True:
        candidate = _LIST_MARKER.sub("", stripped, count=1)
        if candidate == stripped or not candidate:
            break
        stripped = candidate
    if stripped != text:
        changes.append("removed list numbering/bullet")
        text = stripped
    tidy = re.sub(r"\s*-+>\s*", " -> ", text)
    tidy = re.sub(r"\s+([,.;:!?])", r"\1", tidy)
    tidy = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", tidy)
    tidy = re.sub(r"\s{2,}", " ", tidy).strip().rstrip(" ,;:-")
    if tidy != text:
        changes.append("normalised punctuation and separators")
        text = tidy
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
        changes.append("capitalised first letter")
    return text, tuple(changes)


def suggest_titles(cases: Iterable[ImportedTestCase]) -> tuple[TitleSuggestion, ...]:
    suggestions = []
    for case in cases:
        original = case.original_data.get(_title_column(case)) if case.original_data else None
        original = original if isinstance(original, str) else case.test_scenario
        if not original or not original.strip():
            continue
        proposed, changes = propose_title(original)
        if proposed and proposed != original:
            reference = case_reference(case)
            suggestions.append(TitleSuggestion(
                _stable_id("title", *map(str, _ref_key(reference)), original, proposed),
                reference, original, proposed, changes,
            ))
    return tuple(suggestions)


def _title_column(case: ImportedTestCase) -> str | None:
    from src.qa_analyst.analysis.text_utils import source_columns
    return source_columns(case).get("test_scenario")


# --------------------------------------------------------------------------- duplicates

class DuplicateKind(str, Enum):
    EXACT = "Exact duplicate"
    NEAR = "Near duplicate"
    SEMANTIC = "Semantic duplicate"
    RELATED = "Related but different"


@dataclass(frozen=True)
class OrganisationDuplicate:
    """A pair of source rows with field-level evidence; review-only."""

    finding_id: str
    kind: DuplicateKind
    first: CaseReference
    second: CaseReference
    screens: tuple[str, str]
    title_score: float
    steps_score: float | None
    expected_score: float | None
    reason: str


def _norm(value: str | None) -> str:
    return normalize_scenario_text(value or "")


def _field_score(left: str | None, right: str | None) -> float | None:
    a, b = _norm(left), _norm(right)
    if not a or not b:
        return None
    return round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 4)


def _canon(text: str, rules: DuplicateRules) -> set[str]:
    return {_canonical_token(token) for token in _content_tokens(_norm(text), rules)}


def classify_duplicates(
    cases: Iterable[ImportedTestCase],
    analysis: AnalysisResult,
    categories: Iterable[ScenarioCategory] = (),
    rules: DuplicateRules | None = None,
    *,
    semantic_threshold: float = 0.6,
    related_threshold: float = 0.72,
    max_pairs: int = 200_000,
) -> tuple[OrganisationDuplicate, ...]:
    """Refine title matches with steps/expected results and add semantic/related pairs."""
    rules = rules or DuplicateRules()
    case_list = list(cases)
    by_key = {(c.source_filename, c.worksheet_name, c.source_row_number): c for c in case_list}
    category_by_key = {_ref_key(item.reference): item.category for item in categories}
    results: dict[tuple[RowKey, RowKey], OrganisationDuplicate] = {}

    for finding in analysis.duplicate_report:
        a = by_key.get(_ref_key(finding.first_test_case_reference))
        b = by_key.get(_ref_key(finding.second_test_case_reference))
        if a is None or b is None:
            continue
        steps, expected = _field_score(a.test_steps, b.test_steps), _field_score(a.expected_result, b.expected_result)
        detail = _detail_text(steps, expected)
        if finding.match_category is DuplicateMatchCategory.EXACT_DUPLICATE:
            differs = any(score is not None and score < 0.999 for score in (steps, expected))
            kind = DuplicateKind.RELATED if differs else DuplicateKind.EXACT
            reason = (
                f"Same scenario title, but steps or expected results differ{detail}; likely different test data or objective."
                if differs else f"{finding.explanation}{detail}"
            )
        else:
            weak = any(score is not None and score < 0.5 for score in (steps, expected))
            kind = DuplicateKind.RELATED if weak else DuplicateKind.NEAR
            reason = (
                f"Similar titles, but steps or expected results differ substantially{detail}."
                if weak else f"{finding.explanation}{detail}"
            )
        _add(results, kind, a, b, finding.similarity_score, steps, expected, reason)

    groups: dict[str, list[ImportedTestCase]] = {}
    for case in case_list:
        if case.test_scenario and case.test_scenario.strip():
            groups.setdefault(normalize_group_label(case.screen_name), []).append(case)
    examined = 0
    for members in groups.values():
        prepared = [(case, _norm(case.test_scenario), tuple(_content_tokens(_norm(case.test_scenario), rules))) for case in members]
        for index, (a, a_norm, a_tokens) in enumerate(prepared):
            for b, b_norm, b_tokens in prepared[index + 1:]:
                examined += 1
                if examined > max_pairs:
                    return _ordered(results)
                pair = _pair_key(a, b)
                if pair in results or a_norm == b_norm or not a_tokens or not b_tokens:
                    continue
                contrast = _contrasting_terms(a_norm, b_norm)
                substituted = _substituted_terms(a_tokens, b_tokens)
                title_score = _similarity(
                    tuple(_canonical_token(t) for t in a_tokens), tuple(_canonical_token(t) for t in b_tokens),
                )
                steps, expected = _field_score(a.test_steps, b.test_steps), _field_score(a.expected_result, b.expected_result)
                if contrast or substituted:
                    # Only behaviour contrasts (valid/invalid, create/update...)
                    # are reported; pure data variants (Manual vs File) are not.
                    objective_terms = tuple(t for t in contrast if not t.isdigit() and t not in _DATA_FLAG_TERMS)
                    if objective_terms and title_score >= related_threshold:
                        terms = ", ".join(objective_terms[:6])
                        _add(results, DuplicateKind.RELATED, a, b, title_score, steps, expected,
                             f"Similar wording ({title_score:.0%}) but different objective or data: differs in {terms}. Not a duplicate.")
                    continue
                left, right = _canon(_combined(a), rules), _canon(_combined(b), rules)
                shared = left & right
                jaccard = len(shared) / len(left | right) if left | right else 0.0
                same_category = category_by_key.get(_case_key(a)) == category_by_key.get(_case_key(b))
                if same_category and len(shared) >= 2 and jaccard >= semantic_threshold:
                    _add(results, DuplicateKind.SEMANTIC, a, b, round(jaccard, 4), steps, expected,
                         f"Same objective ({category_by_key.get(_case_key(a), UNCATEGORISED)}) and {jaccard:.0%} overlap of key terms "
                         f"after folding plurals/verb forms and synonyms (shared: {', '.join(sorted(shared)[:6])})."
                         f"{_detail_text(steps, expected)}")
    return _ordered(results)


# Contrasts that usually encode test data flags rather than a different objective;
# they still block duplicate matches but are not listed as related pairs.
_DATA_FLAG_TERMS = frozenset({"yes", "no", "on", "off"})


def _combined(case: ImportedTestCase) -> str:
    return " ".join(filter(None, (case.test_scenario, case.test_steps, case.expected_result)))


def _detail_text(steps: float | None, expected: float | None) -> str:
    parts = [f"steps {steps:.0%} similar" if steps is not None else "",
             f"expected results {expected:.0%} similar" if expected is not None else ""]
    parts = [part for part in parts if part]
    return f" ({'; '.join(parts)})" if parts else ""


def _add(results, kind, a, b, title_score, steps, expected, reason) -> None:
    first, second = sorted((a, b), key=_case_key)
    key = (_case_key(first), _case_key(second))
    results[key] = OrganisationDuplicate(
        finding_id=_stable_id("duplicate", *map(str, key[0]), *map(str, key[1])),
        kind=kind, first=case_reference(first), second=case_reference(second),
        screens=(first.screen_name or "", second.screen_name or ""),
        title_score=round(title_score, 4), steps_score=steps, expected_score=expected, reason=reason,
    )


def _ordered(results) -> tuple[OrganisationDuplicate, ...]:
    return tuple(results[key] for key in sorted(results))


# --------------------------------------------------------------------------- result

@dataclass(frozen=True)
class OrganisationResult:
    """All organisation outputs for one validated upload."""

    screen_suggestions: tuple[ScreenConsolidationSuggestion, ...]
    categories: tuple[ScenarioCategory, ...]
    title_suggestions: tuple[TitleSuggestion, ...]
    duplicates: tuple[OrganisationDuplicate, ...]
    ai_categorised: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)


def build_organisation(cases: Iterable[ImportedTestCase], analysis: AnalysisResult) -> OrganisationResult:
    case_list = tuple(cases)
    categories = tuple(categorise_case(case) for case in case_list)
    return OrganisationResult(
        screen_suggestions=suggest_screen_consolidation(case_list),
        categories=categories,
        title_suggestions=suggest_titles(case_list),
        duplicates=classify_duplicates(case_list, analysis, categories),
    )


# --------------------------------------------------------------------------- helpers

def _ref_key(reference: CaseReference) -> RowKey:
    return (reference.source_filename, reference.worksheet_name, reference.original_row_number)


def _case_key(case: ImportedTestCase) -> RowKey:
    return (case.source_filename, case.worksheet_name, case.source_row_number)


def _pair_key(a: ImportedTestCase, b: ImportedTestCase) -> tuple[RowKey, RowKey]:
    first, second = sorted((_case_key(a), _case_key(b)))
    return (first, second)


def _stable_id(*parts: Any) -> str:
    return hashlib.sha256("\0".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:24]
