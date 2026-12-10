"""Validation of structured test steps against what exploration actually discovered.

A test case is only accepted when every step references a real screen/element, uses an action that
fits the element, never touches a destructive element, never carries a credential literal, makes no
assumption the exploration did not observe, and verifies its own outcome: a case may not end with an
unverified action, and a state-changing action must be followed by a check of the resulting state.
"""

from __future__ import annotations

import re

from . import samples
from .models import NEGATIVE_CATEGORIES, Element, Screen, TestCase, TestCaseDraft, TestStep
from .quality import enrich

MAX_STEPS = 20
MAX_VALUE_LEN = 500
SECRET_ENV = re.compile(r"^AUTOTEST_[A-Z0-9_]{2,40}$")
_FILLABLE = {"input", "textarea"}
_VALIDATABLE = {"input", "textarea", "select"}
_CLICKABLE = {"link", "button", "checkbox", "radio"}
_ACTIONS = {"click", "fill", "select", "check", "reload", "press", "blur", "upload", "drag"}
PRESS_KEYS = {"End", "Home", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Enter",
              "Escape", "Tab", "Space"}
_ASSERTIONS = {"expect_visible", "expect_hidden", "expect_text", "expect_url", "expect_invalid", "expect_valid",
               "expect_enabled", "expect_disabled", "expect_value", "expect_number", "expect_changed",
               "expect_accessible_name", "expect_no_text", "expect_order"}
_NUMBER_VALUE = re.compile(r"^([+=-])(\d{1,4})$")
_FIRST_NUMBER = re.compile(r"\d+")
_NUMERIC = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
UNKNOWN = "?"  # current screen after an action whose destination was not observed (e.g. a POST submit)


_LOADING_TEXT = re.compile(r"(?i)^\s*(loading|please wait|saving|processing|fetching)\b[\s.\u2026!]*$")


def evidence_text(text: str) -> bool:
    """Can finding this text on the page show that something happened? Not a loading indicator (it is there only
    while the page waits, so a check of it depends on timing) and not a fragment so short that it turns up inside
    unrelated text (Playwright text checks match substrings: '10' is found in '2010' or '10 items')."""
    t = (text or "").strip()
    if _LOADING_TEXT.match(t):
        return False
    return len(t) >= 3 and (re.search(r"[^\W\d_]", t) is not None or len(t) >= 4)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


_CORPUS_CACHE: dict[tuple, str] = {}


def _text_corpus(screens: list[Screen]) -> str:
    key = tuple(id(s) for s in screens)
    if key in _CORPUS_CACHE:
        return _CORPUS_CACHE[key]
    parts = []
    for s in screens:
        parts += [s.title, *s.headings, *(s.aria_snapshot or "").splitlines(), *(e.label for e in s.elements),
                  *s.texts, *s.appeared]
    # one entry per element/line, joined by a character no expected text contains: a text that only exists by
    # running two separate elements together ("Welcome, Admin." + "Choose a role") is never on the page as such
    corpus = "\x1e".join(_norm(p) for p in parts if p)
    if len(_CORPUS_CACHE) > 512:
        _CORPUS_CACHE.clear()
    _CORPUS_CACHE[key] = corpus
    return corpus


def state_after(screens: list[Screen], current: str | None, element_id: str, action: str,
                value: str | None, filled: dict[str, str] | None = None) -> str | None:
    """The observed state reached from screen `current` by doing `action` (with `value`) on `element_id`.
    A state that exploring reached only after filling fields (a multi-step form's "Next") is reached only when
    this case filled those fields with the same values; the state needing the most such fields wins."""
    filled = filled or {}
    found = [s for s in screens
             if s.kind == "state" and s.parent_id == current and s.entry == [element_id]
             and s.trigger_action == action and (s.trigger_value or "") == (value or "")
             and all(filled.get(k) == v for k, v in s.fills.items())]
    return max(found, key=lambda s: len(s.fills)).id if found else None


def _has_constraint(el: Element, value: str) -> bool:
    """Could the browser's built-in validation reject `value` for this element?"""
    if value == "":
        return el.required
    if el.pattern or (el.min_length and len(value) < el.min_length):
        return True
    if (el.input_type or "") == "number":  # only an observed min/max can make a number invalid
        try:
            number = float(value)
        except ValueError:
            return False
        return (el.min_value is not None and number < el.min_value) or (el.max_value is not None and number > el.max_value)
    return (el.input_type or "") in ("email", "url", "date") or el.kind == "select"


def index_elements(screens: list[Screen]) -> dict[str, Element]:
    return {e.id: e for s in screens for e in s.elements}


def normalize(draft: TestCaseDraft, screen_id: str) -> TestCaseDraft:
    """Ensure each case starts by opening its own screen."""
    steps = list(draft.steps)
    if not steps or steps[0].action != "goto":
        steps.insert(0, TestStep(action="goto", screen_id=screen_id))
    return draft.model_copy(update={"steps": steps, "title": draft.title.strip()[:200],
                                    "functionality": draft.functionality.strip()[:60]})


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


def requires_writes(case: TestCaseDraft, screens: list[Screen]) -> bool:
    """Does the case change server state (a write click, or a screen whose setup performs one)?"""
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    for step in case.steps:
        if step.action == "goto" and screens_by_id.get(step.screen_id or "") and screens_by_id[step.screen_id].setup:
            return True
        el = elements.get(step.element_id or "")
        if step.action == "lifecycle":
            return True
        if step.action == "click" and el and el.writes:
            return True
    return False


def _after_get_form(el: Element, screens: list[Screen], filled: dict[str, str], elements: dict[str, Element]) -> str:
    """Which screen a GET form submit leads to, given the value typed into the form's field."""
    from urllib.parse import urlsplit

    action = urlsplit(el.form_action or "").path or "/"
    values = {v for eid, v in filled.items() if elements[eid].form_action == el.form_action}
    for s in screens:
        if s.via and s.via.get("form_action") == action and s.via.get("value") in values:
            return s.id
    return UNKNOWN


def template_sibling(el: Element, target: Screen | None) -> bool:
    """The link leads to another instance of the explored screen's URL template (/products/2.html when
    /products/1.html was explored). Its structure matches but its content (name, heading, URL) was never
    observed, so checks of the explored instance's content would be assumptions."""
    from urllib.parse import urlsplit

    if target is None or el.kind != "link" or not el.href:
        return False
    href, seen = urlsplit(el.href).path, urlsplit(target.url).path
    return href != seen and re.sub(r"\d+", "#", href) == re.sub(r"\d+", "#", seen)


def _identity(el: Element) -> tuple:
    return el.kind, _norm(el.label), el.locator.strategy, el.locator.value


def _same_element(screen: Screen | None, el: Element) -> Element | None:
    """The element of `screen` that is the same control as `el` (ids differ between a page and its states)."""
    if screen is None:
        return None
    if el.id.startswith(screen.id + "-"):
        return el
    key = _identity(el)
    return next((e for e in screen.elements if _identity(e) == key), None)


def background_values(screens_by_id: dict[str, Screen], parent_id: str | None) -> set[tuple]:
    """(field, value) pairs exploration recorded as changed after (nearly) every different action tried on a
    screen. No single action caused them: the screen was still loading when it was recorded and filled them in
    later. Checking such a value after an action proves nothing about that action."""
    children = [s for s in screens_by_id.values() if s.kind == "state" and s.parent_id == parent_id]
    if not parent_id or len(children) < 3:
        return set()
    counts: dict[tuple, int] = {}
    for ch in children:
        els = {e.id: e for e in ch.elements}
        for pair in {(_identity(els[k]), v) for k, v in ch.value_changes.items() if k in els}:
            counts[pair] = counts.get(pair, 0) + 1
    need = max(3, -(-len(children) * 4 // 5))  # at least 80 % of the actions tried there
    return {pair for pair, n in counts.items() if n >= need}


def _tautological(step: TestStep, last_act: tuple[Element, str | None], current: str | None,
                  screens_by_id: dict[str, Screen], elements: dict[str, Element]) -> bool:
    """True when an assertion after an action would hold whether or not the action had any effect: the control
    acted on, or any control that was already shown (in the same state) before the action, or text that was
    already on the page before it."""
    acted_on, before = last_act
    shown_before = screens_by_id.get(before or "")
    if step.action in ("expect_visible", "expect_enabled", "expect_disabled", "expect_accessible_name"):
        if step.element_id == acted_on.id:
            return True
        target = elements.get(step.element_id or "")
        prior = _same_element(shown_before, target) if target is not None else None
        if prior is None:
            return False
        if step.action == "expect_enabled":
            return not prior.disabled
        if step.action == "expect_disabled":
            return prior.disabled
        return True
    if step.action == "expect_text" and shown_before is not None:
        return _norm(step.value or "") in _text_corpus([shown_before])
    if step.action == "expect_url" and shown_before is not None:
        reached = screens_by_id.get(step.screen_id or "")
        return reached is not None and reached.path.split("?")[0] == shown_before.path.split("?")[0]
    return False


def _only_echoes_input(case: TestCaseDraft, elements: dict[str, Element]) -> bool:
    """All checks are expect_value of literally typed text in fields that cannot alter it (no maxlength or
    number range), or of the option a select was just set to: Playwright sets exactly that value, so the
    check cannot fail and verifies no application behaviour."""
    checks = [s for s in case.steps if s.action in _ASSERTIONS]
    filled = {s.element_id for s in case.steps if s.action in ("fill", "select")}
    if not checks or any(s.action != "expect_value" or s.element_id not in filled for s in checks):
        return False
    for s in checks:
        el = elements.get(s.element_id or "")
        if el is None or el.max_length or (el.input_type == "number"):
            return False
    return True


def validate_case(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    screens_by_id = {s.id: s for s in screens}
    if getattr(case, "automation", "automated") == "manual":  # listed for a tester, never executed
        from .manual import validate as validate_manual

        return validate_manual(case, screens_by_id)
    if any(st.action == "lifecycle" for st in case.steps):  # test-environment mode: own-record lifecycle
        from .lifecycle import validate as validate_lifecycle

        return (["Title is empty."] if not case.title.strip() else []) + validate_lifecycle(case, screens_by_id)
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
    start: str | None = None
    current: str | None = None
    last_fill: dict[str, str] = {}  # element id -> last literal value filled/selected
    chosen_options: list[str] = []  # options this case selected (re-finding one as text proves nothing)
    acted = False  # an action happened since the case opened its screen
    wrote = False  # a state-changing action happened
    pending_action: str | None = None  # last action not yet followed by an assertion
    pending_write: str | None = None  # last write not yet followed by a state check
    # Oracle quality for the last action: (element, screen it was done on) until a check proves something.
    # Re-checking a control that was already shown, or text the page showed before the action, passes even when
    # the action did nothing, so such a check is not evidence of the outcome.
    last_act: tuple[Element, str | None] | None = None
    acted_from: Screen | None = None  # the screen the most recent action was done on
    last_verb = "click"
    visited: set[str] = set()  # screens this case has been on
    fill_base: str | None = None  # the screen a run of fill/select/check steps started on
    for n, step in enumerate(case.steps, 1):
        where = f"Step {n} ({step.action})"
        if current:
            visited.add(current)
        if step.action in ("fill", "select", "check", "blur"):
            fill_base = current if fill_base is None else fill_base
            fill_base_before = None
        else:
            fill_base_before, fill_base = fill_base, None
        if step.value is not None and len(step.value) > MAX_VALUE_LEN:
            issues.append(f"{where}: value too long.")
        if step.action in _ASSERTIONS:
            pending_action = None
            if last_act and not _tautological(step, last_act, current, screens_by_id, elements):
                last_act = None
        if step.action in ("goto", "expect_url"):
            screen = screens_by_id.get(step.screen_id or "")
            if not screen:
                issues.append(f"{where}: unknown screen '{step.screen_id}'.")
                continue
            if step.action == "expect_url":
                here = screens_by_id.get(current or "")
                if not here or here.path.split("?")[0] != screen.path.split("?")[0]:
                    issues.append(f"{where}: navigation to {screen.id} was never observed from the previous "
                                  "steps (unsupported assumption).")
                pending_write = None
            else:
                if start is None:
                    start = screen.id
                if screen.error is None and screen.setup:
                    wrote = True
                last_fill = {}
                parent = screens_by_id.get(screen.parent_id or "")
                if screen.kind == "state" and parent is not None and not screen.setup and screen.entry:
                    # opening a state repeats the action that showed it: its checks must show that action's effect
                    trigger = next((e for e in parent.elements if e.id == screen.entry[0]), None)
                    if trigger is not None:
                        last_act, acted_from = (trigger, parent.id), parent
                        last_verb = screen.trigger_action or "click"
                else:
                    last_act = None
            current = screen.id
            continue
        if step.action == "reload":
            acted = True
            last_act = None
            continue
        if step.action == "expect_text":
            text = (step.value or "").strip()
            if not text:
                issues.append(f"{where}: expected text is empty.")
            elif _norm(text) in {_norm(v) for v in chosen_options}:
                issues.append(f"{where}: '{text[:60]}' is the option this case just chose; finding it again proves "
                              "nothing about what the choice did (check what changed, or use expect_value).")
            elif _norm(text) not in corpus:
                issues.append(f"{where}: text '{text[:60]}' was never seen during exploration "
                              "(unsupported assumption about the page).")
            elif not evidence_text(text):
                issues.append(f"{where}: '{text[:60]}' is a loading message or too short to identify anything "
                              "(text checks match inside other text, and a loading message is only there while "
                              "the page waits).")
            elif start and _norm(text) not in _text_corpus([screens_by_id[start]]):
                pending_write = None  # text that the starting page did not show: evidence of a change
            continue

        if step.action == "expect_order":
            # Order is evidence only when exploration saw this exact action reverse these two texts.
            here = screens_by_id.get(current or "")
            pair = [_norm(step.value or ""), _norm(step.other or "")]
            if not all(pair) or pair[0] == pair[1]:
                issues.append(f"{where}: expect_order needs two different texts.")
            elif not (here and here.parent_id == start and pair in [[_norm(a), _norm(b)] for a, b in here.order]):
                issues.append(f"{where}: this order of '{(step.value or '')[:40]}' and '{(step.other or '')[:40]}' "
                              "was never observed after this action (unsupported assumption).")
            elif not acted:
                issues.append(f"{where}: nothing happened before checking the order.")
            continue

        if step.action == "expect_no_text":
            # Absence is evidence only for text the case's first screen showed and the screen reached did not.
            text = _norm(step.value or "")
            here = screens_by_id.get(current or "")
            if not text:
                issues.append(f"{where}: text to be absent is empty.")
            elif here and here.parent_id in visited and text in {_norm(t) for t in here.disappeared}:
                pass  # observed: shown on a screen this case passed through and gone after this exact action
            elif not start or text not in _text_corpus([screens_by_id[start]]):
                issues.append(f"{where}: the case's first screen never showed '{step.value[:60]}', so its absence "
                              "proves nothing.")
            elif not here:
                issues.append(f"{where}: absence can only be checked on a screen that was observed.")
            elif text in _text_corpus([here]):
                issues.append(f"{where}: screen {here.id} showed '{step.value[:60]}' during exploration "
                              "(unsupported assumption).")
            elif not acted:
                issues.append(f"{where}: nothing happened before checking that text disappeared.")
            continue

        el = elements.get(step.element_id or "")
        if not el:
            issues.append(f"{where}: unknown element '{step.element_id}'.")
            continue
        # A state is the same page with something opened: a control of that page may be used again there,
        # but only where exploration observed what doing so leads to (e.g. a second click that collapses).
        observed_next = state_after(screens, current, el.id, step.action,
                                    None if step.action == "click" else
                                    step.other if step.action == "drag" else step.value) \
            if step.action in _ACTIONS and current not in (None, UNKNOWN) else None
        # Fields filled in a row and then a button: exploring did exactly that on the screen where the filling
        # began (a multi-step form's "Next"), even if one of the fills showed something on its own meanwhile.
        base = fill_base_before or current
        after_fills = state_after(screens, base, el.id, "click", None, last_fill) \
            if step.action == "click" and base not in (None, UNKNOWN) and last_fill else None
        if after_fills and not screens_by_id[after_fills].fills:
            after_fills = None
        on_screen = current not in (None, UNKNOWN) and (el.id.startswith(current + "-") or bool(observed_next)) \
            or bool(after_fills)
        if not on_screen and not el.global_nav:
            if current is None:
                issues.append(f"{where}: the screen reached by the previous step was not explored.")
            elif current == UNKNOWN:
                issues.append(f"{where}: the page after the previous action was never observed; only global "
                              "navigation elements (header/footer) can be checked there.")
            else:
                issues.append(f"{where}: element {el.id} is not on the current screen {current}.")
        if step.action in _ACTIONS:
            acted = True
            pending_action = f"{step.action} '{el.label}'"
            last_act, acted_from = (el, current), screens_by_id.get(current or "")
            last_verb = step.action
        if step.action == "click":
            if el.kind not in _CLICKABLE:
                issues.append(f"{where}: {el.kind} '{el.label}' cannot be clicked.")
            if el.destructive:
                issues.append(f"{where}: '{el.label}' is destructive/payment-related and is never clicked.")
            if el.disabled:
                issues.append(f"{where}: '{el.label}' was observed disabled; clicking it cannot succeed "
                              "(use expect_disabled).")
            if el.writes:
                wrote = True
                pending_write = f"'{el.label}'"
            if after_fills:
                current = after_fills  # e.g. the next step of a form, reached with the values this case entered
            elif observed_next and not el.id.startswith((current or "") + "-"):
                current = observed_next
            elif el.kind == "button" and el.form_method == "get" and el.form_action:
                current = _after_get_form(el, screens, last_fill, elements)
            elif el.target_screen_id and template_sibling(el, screens_by_id.get(el.target_screen_id)):
                current = None  # same template, different item: that page itself was not explored
            elif el.target_screen_id:
                current = el.target_screen_id
            elif el.kind == "link" or el.writes or (el.kind == "button" and el.form_action):
                current = UNKNOWN if (el.writes or el.form_action) else None  # unexplored destination
        elif step.action == "fill":
            if el.kind not in _FILLABLE:
                issues.append(f"{where}: {el.kind} '{el.label}' cannot be filled.")
            if el.disabled:
                issues.append(f"{where}: '{el.label}' was observed disabled.")
            if el.readonly:
                issues.append(f"{where}: '{el.label}' is read-only; nothing can be typed into it "
                              "(check what it shows with expect_value instead).")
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
            if (el.input_type or "") == "number" and step.value and not _NUMERIC.match(step.value.strip()):
                issues.append(f"{where}: '{el.label}' is a number field; browsers refuse non-numeric typing, so "
                              f"{step.value[:20]!r} cannot be entered (test numbers out of range instead).")
        elif step.action == "select":
            if el.kind != "select":
                issues.append(f"{where}: '{el.label}' is not a select.")
            elif el.options and step.value not in el.options:
                issues.append(f"{where}: option '{step.value}' does not exist.")
            else:
                chosen_options.append(step.value or "")
                current = state_after(screens, current, el.id, "select", step.value) or current
        elif step.action == "press":
            if step.value not in PRESS_KEYS:
                issues.append(f"{where}: key {step.value!r} is not allowed.")
            elif el.disabled:
                issues.append(f"{where}: '{el.label}' was observed disabled.")
            else:
                current = state_after(screens, current, el.id, "press", step.value) or current
        elif step.action == "blur":
            if el.kind not in _FILLABLE:
                issues.append(f"{where}: '{el.label}' cannot lose focus as a field.")
            else:
                current = state_after(screens, current, el.id, "fill", last_fill.get(el.id)) or current
        elif step.action == "drag":
            target = elements.get(step.other or "")
            if el.kind != "draggable" or not target or target.kind != "draggable":
                issues.append(f"{where}: drag needs two draggable items of the same list.")
            elif target.drag_group != el.drag_group or target.id.split("-")[0] != el.id.split("-")[0]:
                issues.append(f"{where}: '{el.label}' and '{target.label}' are not in the same list.")
            else:
                current = state_after(screens, current, el.id, "drag", target.id) or current
        elif step.action == "upload":
            if el.kind != "file":
                issues.append(f"{where}: '{el.label}' is not a file field.")
            elif not samples.known(step.value):
                issues.append(f"{where}: upload takes one of AutoTest's own sample files, not {step.value!r}.")
            elif el.disabled:
                issues.append(f"{where}: '{el.label}' was observed disabled.")
            else:
                current = state_after(screens, current, el.id, "upload", step.value) or current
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
            if step.action == "expect_invalid" and filled is None and not el.required:
                issues.append(f"{where}: '{el.label}' is not required, so it is not invalid without input.")
            if (step.action == "expect_invalid" and el.max_length and filled is not None
                    and len(filled) > el.max_length and filled.strip()
                    and not (el.min_length and len(filled) < el.min_length)
                    and (el.input_type or "") not in ("email", "url", "number")):
                issues.append(f"{where}: maxlength is enforced by truncating input, not by field validity; "
                              f"an over-long value cannot make '{el.label}' invalid.")
        elif step.action in ("expect_enabled", "expect_disabled"):
            if el.kind in ("link",):
                issues.append(f"{where}: links have no enabled/disabled state.")
            elif step.action == "expect_disabled" and not el.disabled:
                issues.append(f"{where}: '{el.label}' was observed enabled (unsupported assumption).")
            elif step.action == "expect_enabled" and el.disabled:
                issues.append(f"{where}: '{el.label}' was observed disabled (unsupported assumption).")
        elif step.action == "expect_value":
            here = screens_by_id.get(current or "")
            if el.kind not in _VALIDATABLE:
                issues.append(f"{where}: '{el.label}' has no value.")
            elif here is not None and here.value_changes.get(el.id) == step.value \
                    and (_identity(el), step.value) not in background_values(screens_by_id, here.parent_id):
                pending_write = None  # a value the page itself changed (e.g. a quantity stepper), as observed
            elif here is not None and here.value_changes.get(el.id) == step.value \
                    and last_fill.get(el.id) != step.value:
                issues.append(f"{where}: '{el.label}' showed {step.value!r} after nearly every action tried on "
                              f"{here.parent_id}: the page was still loading it, so this action did not cause it.")
            elif last_fill.get(el.id) != step.value:
                issues.append(f"{where}: expect_value must check a value this case entered or selected.")
        elif step.action == "expect_number":
            m = _NUMBER_VALUE.match(step.value or "")
            observed = _FIRST_NUMBER.search(el.label or "")
            if not m:
                issues.append(f"{where}: value must look like '+1', '-1' or '=0'.")
            elif not observed:
                issues.append(f"{where}: '{el.label}' showed no number during exploration.")
            elif m.group(1) == "=":
                if acted or int(m.group(2)) != int(observed.group()):
                    issues.append(f"{where}: an absolute count is only allowed for the observed initial value "
                                  f"({observed.group()}); use a relative change after actions.")
            elif not acted:
                issues.append(f"{where}: a relative change needs an action before it.")
            if start and not (el.global_nav or el.id.startswith(start + "-")):
                issues.append(f"{where}: counts are compared with the case's first screen, so the element must be "
                              "global navigation or on that screen.")
            pending_write = None
        elif step.action == "expect_changed":
            if not acted:
                issues.append(f"{where}: nothing happened before checking for a change.")
            if start and not (el.global_nav or el.id.startswith(start + "-")):
                issues.append(f"{where}: changes are compared with the case's first screen, so the element must be "
                              "global navigation or on that screen.")
            pending_write = None
        elif step.action == "expect_accessible_name":
            if el.locator.strategy in ("role", "label"):
                issues.append(f"{where}: '{el.label}' is located by its accessible name, so checking that the name "
                              "exists cannot fail (tautological).")
        elif step.action == "expect_hidden":
            pending_write = None  # something that was visible went away: evidence of a change
        elif step.action == "expect_visible" and pending_write and el.global_nav and case.category in NEGATIVE_CATEGORIES:
            # Negative case: the expected result is "state unchanged" (e.g. still signed out). Only meaningful
            # because the executor reports any case whose write was blocked as 'blocked', never 'passed'.
            pending_write = None
            last_act = None
        # Otherwise expect_visible never verifies a write: the element was already there before the action.
        if step.action in ("fill", "select") and step.value is not None:
            last_fill[el.id] = step.value
        elif step.action == "check":
            last_fill[el.id] = "check"  # how exploring records a ticked box it filled before "Next"
    if _only_echoes_input(case, elements):
        issues.append("The case only reads back the text it typed; that passes for any editable field and "
                      "verifies no behaviour (check validity, a result page or a length/range limit instead).")
    if last_act and not pending_action and case.steps[-1].action in _ASSERTIONS:
        doing = {"click": "clicking", "fill": "typing into", "select": "choosing in", "check": "ticking",
                 "blur": "leaving", "press": "pressing a key on", "upload": "choosing a file in",
                 "drag": "dragging"}.get(last_verb, "using")
        noun = "click" if last_verb == "click" else "action"
        issues.append(f"The checks after {doing} '{last_act[0].label}' would also pass if the {noun} did nothing "
                      "(re-checking a control or text that was already on the page before it is not evidence).")
    if pending_action:
        issues.append(f"The case ends with {pending_action} and never checks its outcome "
                      "(a click or input is not proof that it worked).")
    if pending_write:
        issues.append(f"The state-changing action {pending_write} is never verified (check a count, a changed "
                      "element, the resulting page or persisted data).")
    return issues


# ---- duplicate detection -------------------------------------------------------------
def _element_identity(el: Element) -> tuple:
    from urllib.parse import urlsplit

    target = urlsplit(el.href).path if el.href else (urlsplit(el.form_action).path if el.form_action else "")
    return el.kind, _norm(el.label), target


def intent_key(case: TestCaseDraft, screens: list[Screen]) -> tuple:
    """What the case does, independent of which copy of a shared element it uses.

    Two cases clicking the global 'Log In' link from different pages and checking the same destination
    have the same intent. Different inputs or different checks are different intents.
    """
    screens_by_id = {s.id: s for s in screens}
    elements = index_elements(screens)
    steps = list(case.steps)
    core = [elements.get(s.element_id or "") for s in steps[1:] if s.element_id]
    only_global = bool(core) and all(e is not None and e.global_nav for e in core)
    out = []
    for i, s in enumerate(steps):
        if s.action == "goto" and i == 0 and only_global:
            out.append(("goto", "*"))  # the page it started from does not change what is tested
            continue
        if s.screen_id:
            sc = screens_by_id.get(s.screen_id)
            out.append((s.action, sc.template or sc.path if sc else s.screen_id)
                       + ((s.value or "",) if s.action == "lifecycle" else ()))  # the stage is what it tests
            continue
        el = elements.get(s.element_id or "")
        out.append((s.action, _element_identity(el) if el else s.element_id, _norm(s.value or ""), s.secret_env))
    return tuple(out)


def signature(case: TestCaseDraft) -> tuple:
    return tuple((s.action, s.element_id, s.screen_id, s.value, s.secret_env) for s in case.steps)


def review_issues(case: TestCaseDraft, screens: list[Screen]) -> list[str]:
    """Validation plus wording rules: used for new proposals and human edits (not for stored cases at run time)."""
    from .quality import wording_issues

    return validate_case(case, screens) + wording_issues(case, screens)


def accept_drafts(
    drafts: list[tuple[str, TestCaseDraft, str]],
    screens: list[Screen],
    start_index: int = 1,
    repairs: list[str] | None = None,
    duplicates: list[dict] | None = None,
) -> tuple[list[TestCase], list[str]]:
    """Normalize, validate and de-duplicate (screen_id, draft, source) triples.

    Duplicates are detected by title on the same screen, by exact step signature and by intent
    (see intent_key). Each rejected duplicate is recorded in `duplicates` with the case it duplicates.
    """
    accepted: list[TestCase] = []
    rejected: list[str] = []
    titles: dict[tuple, str] = {}
    intents: dict[tuple, str] = {}
    for screen_id, draft, source in drafts:
        draft = normalize(draft, screen_id)
        draft, notes = repair_screen_id_clicks(draft, screens)
        if notes and repairs is not None:
            repairs += [f"[{screen_id}/{source}] '{draft.title}': {n}" for n in notes]
        issues = review_issues(draft, screens)
        if issues:
            rejected.append(f"[{screen_id}/{source}] '{draft.title}': {issues[0]}")
            continue
        title_key = (screen_id, _norm(draft.title))
        intent = intent_key(draft, screens)
        dup_of, reason = None, ""
        if title_key in titles:
            dup_of, reason = titles[title_key], "same title on this screen"
        elif intent in intents:
            dup_of, reason = intents[intent], "same actions, data and checks"
        if dup_of:
            rejected.append(f"[{screen_id}/{source}] '{draft.title}': duplicate of {dup_of} ({reason})")
            if duplicates is not None:
                duplicates.append({"screen_id": screen_id, "title": draft.title, "source": source,
                                   "duplicate_of": dup_of, "reason": reason})
            continue
        case_id = f"TC-{start_index + len(accepted):03d}"
        titles[title_key] = intents[intent] = case_id
        accepted.append(enrich(TestCase(id=case_id, screen_id=screen_id, source=source,
                                        requires_writes=requires_writes(draft, screens), **draft.model_dump()),
                               screens))
    return accepted, rejected
