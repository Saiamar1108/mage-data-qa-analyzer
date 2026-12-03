"""Validation of structured test steps against what exploration actually discovered.

A test case is only accepted when every step references a real screen/element, uses an
action that fits the element, never touches a destructive element, and never carries a
credential literal.
"""

from __future__ import annotations

import re

from .models import Element, Screen, TestCase, TestCaseDraft, TestStep

MAX_STEPS = 15
MAX_VALUE_LEN = 500
SECRET_ENV = re.compile(r"^AUTOTEST_[A-Z0-9_]{2,40}$")
_FILLABLE = {"input", "textarea"}
_VALIDATABLE = {"input", "textarea", "select"}
_CLICKABLE = {"link", "button", "checkbox", "radio"}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _text_corpus(screens: list[Screen]) -> str:
    parts = []
    for s in screens:
        parts += [s.title, *s.headings, s.aria_snapshot, *(e.label for e in s.elements)]
    return _norm(" \n ".join(p for p in parts if p))


def _has_constraint(el: Element, value: str) -> bool:
    """Could the browser's built-in validation reject `value` for this element?"""
    if value == "":
        return el.required
    if el.pattern or (el.min_length and len(value) < el.min_length):
        return True
    return (el.input_type or "") in ("email", "url", "number", "date") or el.kind == "select"


def index_elements(screens: list[Screen]) -> dict[str, Element]:
    return {e.id: e for s in screens for e in s.elements}


def normalize(draft: TestCaseDraft, screen_id: str) -> TestCaseDraft:
    """Ensure each case starts by opening its own screen."""
    steps = list(draft.steps)
    if not steps or steps[0].action != "goto":
        steps.insert(0, TestStep(action="goto", screen_id=screen_id))
    return draft.model_copy(update={"steps": steps, "title": draft.title.strip()[:200]})


_SCREEN_ID = re.compile(r"^S\d+$")


def repair_screen_id_clicks(draft: TestCaseDraft, screens: list[Screen]) -> tuple[TestCaseDraft, list[str]]:
    """Fix click(element_id="S13") when exactly one safe element on the current screen navigates to S13.

    Only an unambiguous, discovered mapping is applied; anything else is left for the validator to reject.
    """
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    steps, notes, current = list(draft.steps), [], None
    for i, step in enumerate(steps):
        if step.action in ("goto", "expect_url"):
            current = step.screen_id
            continue
        if step.action == "click" and _SCREEN_ID.match(step.element_id or "") and current in screens_by_id:
            target = step.element_id
            matches = [e for e in screens_by_id[current].elements
                       if e.target_screen_id == target and not e.destructive]
            if len(matches) == 1:
                steps[i] = step.model_copy(update={"element_id": matches[0].id})
                notes.append(f"click {target} -> {matches[0].id} ('{matches[0].label}')")
        el = elements.get(steps[i].element_id or "")
        if steps[i].action == "click" and el and el.target_screen_id:
            current = el.target_screen_id
    return (draft.model_copy(update={"steps": steps}) if notes else draft), notes


def validate_case(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    issues: list[str] = []
    if not case.title.strip():
        issues.append("Title is empty.")
    if not case.steps:
        return issues + ["Test case has no steps."]
    if len(case.steps) > MAX_STEPS:
        issues.append(f"Too many steps (max {MAX_STEPS}).")
    if case.steps[0].action != "goto":
        issues.append("First step must be 'goto'.")

    corpus = _text_corpus(screens)
    current: str | None = None
    last_fill: dict[str, str] = {}  # element id -> last literal value filled
    for n, step in enumerate(case.steps, 1):
        where = f"Step {n} ({step.action})"
        if step.value is not None and len(step.value) > MAX_VALUE_LEN:
            issues.append(f"{where}: value too long.")
        if step.action in ("goto", "expect_url"):
            screen = screens_by_id.get(step.screen_id or "")
            if not screen:
                issues.append(f"{where}: unknown screen '{step.screen_id}'.")
                continue
            if step.action == "expect_url":
                here = screens_by_id.get(current or "")
                if not here or here.path != screen.path:
                    issues.append(f"{where}: navigation to {screen.id} was never observed from the previous "
                                  "steps (unsupported assumption).")
            current = screen.id
            continue
        if step.action == "expect_text":
            text = (step.value or "").strip()
            if not text:
                issues.append(f"{where}: expected text is empty.")
            elif _norm(text) not in corpus:
                issues.append(f"{where}: text '{text[:60]}' was never seen during exploration "
                              "(unsupported assumption about the page).")
            continue

        el = elements.get(step.element_id or "")
        if not el:
            issues.append(f"{where}: unknown element '{step.element_id}'.")
            continue
        if current is None:
            issues.append(f"{where}: the screen reached by the previous step was not explored.")
        elif not el.id.startswith(current + "-"):
            issues.append(f"{where}: element {el.id} is not on the current screen {current}.")
        if step.action == "click":
            if el.kind not in _CLICKABLE:
                issues.append(f"{where}: {el.kind} '{el.label}' cannot be clicked.")
            if el.destructive:
                issues.append(f"{where}: '{el.label}' is destructive/payment-related and is never clicked.")
            if el.kind == "link" or el.target_screen_id:
                current = el.target_screen_id  # None for links we did not explore
        elif step.action == "fill":
            if el.kind not in _FILLABLE:
                issues.append(f"{where}: {el.kind} '{el.label}' cannot be filled.")
            if el.sensitive and step.value == "" and not step.secret_env:
                pass  # leaving a credential field empty is fine: no secret involved
            elif el.sensitive:
                if step.value:
                    issues.append(f"{where}: sensitive field '{el.label}' must use secret_env, not a literal.")
                if not SECRET_ENV.match(step.secret_env or ""):
                    issues.append(f"{where}: sensitive field needs secret_env like AUTOTEST_PASSWORD.")
            elif step.secret_env and not SECRET_ENV.match(step.secret_env):
                issues.append(f"{where}: secret_env must match AUTOTEST_<NAME>.")
            elif step.value is None and not step.secret_env:
                issues.append(f"{where}: fill needs a value (use \"\" to leave a field empty).")
        elif step.action == "select":
            if el.kind != "select":
                issues.append(f"{where}: '{el.label}' is not a select.")
            elif el.options and step.value not in el.options:
                issues.append(f"{where}: option '{step.value}' does not exist.")
        elif step.action == "check":
            if el.kind not in ("checkbox", "radio"):
                issues.append(f"{where}: '{el.label}' is not a checkbox/radio.")
        elif step.action in ("expect_invalid", "expect_valid"):
            if el.kind not in _VALIDATABLE:
                issues.append(f"{where}: '{el.label}' has no validity state.")
            filled = last_fill.get(el.id)
            if step.action == "expect_invalid" and filled is not None and not _has_constraint(el, filled):
                issues.append(f"{where}: '{el.label}' has no discovered constraint that would reject "
                              f"{filled[:30]!r} (unsupported business-rule assumption).")
            if (step.action == "expect_invalid" and el.max_length and filled is not None
                    and len(filled) > el.max_length and filled.strip()
                    and not (el.min_length and len(filled) < el.min_length)
                    and (el.input_type or "") not in ("email", "url", "number")):
                issues.append(f"{where}: maxlength is enforced by truncating input, not by field validity; "
                              "an over-long value cannot make '{el.label}' invalid.".replace("{el.label}", el.label))
        if step.action == "fill" and step.value is not None:
            last_fill[el.id] = step.value
    return issues


def signature(case: TestCaseDraft) -> tuple:
    return tuple((s.action, s.element_id, s.screen_id, s.value, s.secret_env) for s in case.steps)


def accept_drafts(
    drafts: list[tuple[str, TestCaseDraft, str]],
    screens: list[Screen],
    start_index: int = 1,
    repairs: list[str] | None = None,
) -> tuple[list[TestCase], list[str]]:
    """Normalize, validate and de-duplicate (screen_id, draft, source) triples."""
    accepted: list[TestCase] = []
    rejected: list[str] = []
    seen: set[tuple] = set()
    for screen_id, draft, source in drafts:
        draft = normalize(draft, screen_id)
        draft, notes = repair_screen_id_clicks(draft, screens)
        if notes and repairs is not None:
            repairs += [f"[{screen_id}/{source}] '{draft.title}': {n}" for n in notes]
        issues = validate_case(draft, screens)
        if issues:
            rejected.append(f"[{screen_id}/{source}] '{draft.title}': {issues[0]}")
            continue
        sig = signature(draft)
        title_key = (screen_id, _norm(draft.title))
        if title_key in seen:
            rejected.append(f"[{screen_id}/{source}] '{draft.title}': duplicate title on this screen")
            continue
        seen.add(title_key)
        if sig in seen:
            rejected.append(f"[{screen_id}/{source}] '{draft.title}': duplicate of an earlier test case")
            continue
        seen.add(sig)
        accepted.append(TestCase(id=f"TC-{start_index + len(accepted):03d}", screen_id=screen_id,
                                 source=source, **draft.model_dump()))
    return accepted, rejected
