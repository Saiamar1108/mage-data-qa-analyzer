"""What a test case proves, and whether its wording is specific enough to review.

Every accepted case gets, deterministically from its validated steps:

* ``verification_level`` - the strongest thing a pass demonstrates:
    presence     the page / element is shown (nothing was done to it)
    state        a control's observed state (disabled, invalid while empty, accessible name)
    interaction  an action was performed and its immediate effect was checked (validity after input,
                 a panel hidden after "Close")
    navigation   an action led to the expected screen and that screen's own content rendered
    outcome      a business outcome or state change was verified (a count changed, search results listed
                 the expected item, a filter removed an item that was shown before, a write's result was checked)
  A pass is never reported as more than its level: a presence-only pass does not say a feature works.
* ``verifies`` - the concrete checks a pass relies on, written out from the steps;
* ``trace`` - the screen and element ids the case depends on (traceability to exploration).

Wording rules reject vague titles / expected results such as "check whether the button works".
"""

from __future__ import annotations

import re

from .models import Element, Screen, TestCaseDraft, TestStep

LEVELS = ("presence", "state", "interaction", "navigation", "outcome")
LEVEL_LABELS = {
    "presence": "Presence only: the page or element is shown",
    "state": "Control state: an observed attribute such as disabled, required or an accessible name",
    "interaction": "Interaction: an action was performed and its immediate effect checked",
    "navigation": "Navigation: the action reached the expected screen and its content rendered",
    "outcome": "Outcome: a business result or state change was verified",
}
SEVERITIES = ("critical", "major", "minor", "trivial")

_ACTIONS = {"click", "fill", "select", "check", "reload"}
_VAGUE = re.compile(
    r"(?i)\b(works?|working|functions?|functional|behaves?|operates?)\b"
    r"(\s+(fine|properly|correctly|as expected|well|normally|ok))?"
)
_VAGUE_ONLY = re.compile(r"(?i)^\s*(it\s+)?(should\s+)?(work|works|pass|passes|succeed|succeeds|be ok|be fine)"
                         r"(\s+(fine|properly|correctly|as expected|well|normally))?\.?\s*$")
_SPECIFIC = re.compile(r"['\"‘“«]|\d|/")


# A title may only claim what the checks can show. Each claim names the checks that can back it up.
_CLAIMS = (
    (re.compile(r"(?i)\bnavigates?\s+to\b|\bnavigation\s+(button|link)\b"), {"expect_url"},
     "says it navigates, but no check confirms the screen it reaches (expect_url)"),
    (re.compile(r"(?i)\bfilter(s|ed|ing)?\b"), {"expect_text", "expect_no_text", "expect_number"},
     "says it filters, but no check shows which items are listed or removed"),
    (re.compile(r"(?i)\bmax(imum)?[\s-]*length\b|\bmaxlength\b"), {"expect_value", "expect_invalid", "expect_valid"},
     "claims a length limit, but no check reads the value kept or the field's validity"),
    (re.compile(r"(?i)\boptions?\b"), {"expect_value", "expect_text", "expect_no_text"},
     "claims something about the options, but no check reads an option"),
)
_UNCHECKABLE = re.compile(r"(?i)\b(sensitive|masked|encrypted|securely)\b")
_DEFAULT = re.compile(r"(?i)\bdefault\b")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|‘[^’]*’|“[^”]*”")


def claim_issues(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    """The title claims behaviour that none of the case's checks can show (quoted labels are not claims)."""
    title = _QUOTED.sub(" ", case.title)
    checks = {s.action for s in case.steps}
    issues = [f"Title '{case.title[:80]}' {why}." for rx, backing, why in _CLAIMS
              if rx.search(title) and not checks & backing]
    if _UNCHECKABLE.search(title):
        issues.append(f"Title '{case.title[:80]}' claims '{_UNCHECKABLE.search(title).group(0)}', which no check "
                      "can observe; name what the checks show instead.")
    if _DEFAULT.search(title):
        by_id = {s.id: s for s in screens}
        first = by_id.get(case.steps[0].screen_id or "") if case.steps else None
        first_check = next((i for i, s in enumerate(case.steps) if s.action.startswith("expect")), len(case.steps))
        if (first is not None and first.kind == "state") or any(s.action in _ACTIONS | {"blur", "press"}
                                                                for s in case.steps[:first_check]):
            issues.append(f"Title '{case.title[:80]}' says 'default', but the check runs after an action, not on "
                          "the page as it first opens.")
    return issues


def _specific(text: str, labels: set[str]) -> bool:
    """Quoted text, a number, a path, or the name of a discovered element/screen makes wording specific."""
    low = text.casefold()
    return bool(_SPECIFIC.search(text)) or any(len(lab) > 2 and lab in low for lab in labels)


def wording_issues(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    labels = {(e.label or "").strip().casefold() for s in screens for e in s.elements if e.label} | \
        {(s.name or "").strip().casefold() for s in screens if s.name} | \
        {h.strip().casefold() for s in screens for h in s.headings}
    issues = []
    title, expected = case.title.strip(), case.expected_result.strip()
    if len(title.split()) < 2:
        issues.append(f"Title '{title}' is too short to say what is tested.")
    elif _VAGUE.search(title) and not _specific(title, labels):
        issues.append(f"Title '{title}' is vague: name the control and the observable result instead of 'works'.")
    issues += claim_issues(case, screens)
    if not expected:
        issues.append("Expected result is empty.")
    elif _VAGUE_ONLY.match(expected) or len(expected.split()) < 3:
        issues.append(f"Expected result '{expected}' is vague: state what will be observed.")
    elif _VAGUE.search(expected) and not _specific(expected, labels):
        issues.append(f"Expected result '{expected}' is vague: state what will be observed.")
    return issues


# ---- level ---------------------------------------------------------------------------
def verification_level(case: TestCaseDraft, screens: list[Screen]) -> str:
    elements = {e.id: e for s in screens for e in s.elements}
    steps = case.steps
    level = 0
    acted = False
    wrote = False
    navigated = False
    get_form = False
    for i, st in enumerate(steps):
        el = elements.get(st.element_id or "")
        if st.action in _ACTIONS:
            acted = True
            if st.action == "click" and el is not None:
                wrote = wrote or el.writes
                get_form = get_form or (el.kind == "button" and el.form_method == "get" and bool(el.form_action))
            continue
        if st.action == "goto":
            continue
        if st.action == "lifecycle":  # each stage checks the list page after its action (app/lifecycle.py)
            level = max(level, 4)
            continue
        if st.action in ("expect_number", "expect_changed"):
            level = max(level, 4)
        elif st.action == "expect_url":
            navigated = acted
            level = max(level, 3 if acted else 0)
        elif navigated and get_form and st.action in ("expect_visible", "expect_text", "expect_no_text"):
            level = max(level, 4)  # a search/filter result was checked on the results page
        elif wrote and acted:
            level = max(level, 4)  # a write followed by a check of its resulting state (validated in steps.py)
        elif acted:
            level = max(level, 2)
        elif st.action in ("expect_disabled", "expect_enabled", "expect_invalid", "expect_valid",
                           "expect_accessible_name"):
            level = max(level, 1)
    return LEVELS[level]


# ---- criteria / trace ----------------------------------------------------------------
def _name(el: Element | None, fallback: str | None) -> str:
    return f"'{el.label}'" if el and el.label else (fallback or "the element")


def describe_check(step: TestStep, elements: dict[str, Element], screens: dict[str, Screen]) -> str | None:
    el = elements.get(step.element_id or "")
    n = _name(el, step.element_id)
    sc = screens.get(step.screen_id or "")
    if step.action == "lifecycle":
        from .lifecycle import describe

        return describe(step.value or "", sc)
    return {
        "expect_visible": f"{n} is visible",
        "expect_hidden": f"{n} is not visible",
        "expect_text": f"the page shows the text '{step.value}'",
        "expect_no_text": f"the page does not show the text '{step.value}'",
        "expect_url": f"the browser is on {sc.path if sc else step.screen_id}",
        "expect_invalid": f"{n} fails browser validation",
        "expect_valid": f"{n} passes browser validation",
        "expect_enabled": f"{n} is enabled",
        "expect_disabled": f"{n} is disabled",
        "expect_value": f"{n} holds '{step.value}'",
        "expect_number": (f"the number in {n} equals {str(step.value)[1:]}" if str(step.value).startswith("=")
                          else f"the number in {n} changes by {step.value} from the start of the case"),
        "expect_changed": f"the text of {n} differs from its text at the start of the case",
        "expect_accessible_name": f"{n} exposes a non-empty accessible name to assistive technology",
    }.get(step.action)


def verification_criteria(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    elements = {e.id: e for s in screens for e in s.elements}
    by_id = {s.id: s for s in screens}
    out = []
    for st in case.steps:
        text = describe_check(st, elements, by_id)
        if text and text not in out:
            out.append(text)
    return out


def trace_ids(case: TestCaseDraft) -> list[str]:
    ids: list[str] = []
    for st in case.steps:
        for value in (st.screen_id, st.element_id):
            if value and value not in ids:
                ids.append(value)
    return ids


def default_severity(case: TestCaseDraft, level: str) -> str:
    if case.category == "error_handling" and case.priority == "P":
        return "critical"
    if case.priority == "P" or level == "outcome":
        return "major"
    return "minor"


def default_objective(case: TestCaseDraft) -> str:
    expected = case.expected_result.strip().rstrip(".")
    if not expected:
        return case.title.strip()
    if expected[:1].isupper() and not expected[:2].isupper():  # "The page ..." -> "the page ..."; keep acronyms
        expected = expected[0].lower() + expected[1:]
    return f"Verify that {expected}."


def enrich(case, screens: list[Screen]):
    """Fill objective/severity when missing and compute level, criteria and trace (returns a copy)."""
    if getattr(case, "automation", "automated") == "manual":  # never run: it proves nothing by itself
        return case.model_copy(update={"verification_level": "manual", "verifies": [], "trace": trace_ids(case)})
    level = verification_level(case, screens)
    update = {
        "verification_level": level,
        "verifies": verification_criteria(case, screens),
        "trace": trace_ids(case),
    }
    if not case.objective.strip():
        update["objective"] = default_objective(case)
    if not case.severity:
        update["severity"] = default_severity(case, level)
    return case.model_copy(update=update)
