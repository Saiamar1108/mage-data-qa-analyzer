"""Deterministic test design from exploration facts.

Used when Gemini is not configured or fails for a screen, and always for cross-screen scenarios
(global navigation, search, cart state changes) that need facts from several screens. Every case is
grounded in something exploration observed; when the outcome of an action was never observed, the
case either uses an oracle that does not depend on it (a count, a still-visible sign-in link) or is
not generated at all.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from . import samples
from .models import Element, Screen, TestCaseDraft, TestStep
from .steps import _identity, _norm, _text_corpus, background_values, evidence_text, template_sibling

MAX_CASES_PER_SCREEN = 14
_COUNTER = re.compile(r"\d+")
_CART_ACTION = re.compile(r"(?i)\b(cart|bag|basket|trolley)\b")
_LOGIN_LINK = re.compile(r"(?i)\b(log\s*in|sign\s*in)\b")


# ---- naming ----------------------------------------------------------------------------
def screen_name(screen: Screen) -> str:
    if screen.error:
        return f"{screen.path} (error)"
    if screen.via and screen.via.get("kind") == "filter":
        return f"{_main_heading(screen) or screen.path} ({screen.via.get('field_label')}: {screen.via.get('value')})"[:60]
    if screen.via:
        kind = "no results" if screen.via.get("kind") == "no-results" else f"'{screen.via.get('value')}'"
        return f"Search results ({kind})"[:60]
    if screen.kind == "state" and screen.setup:
        base = _main_heading(screen) or screen.path
        return f"{base} (after {screen.trigger_label.removeprefix('after ')})"[:60]
    if screen.kind == "state" and screen.trigger_label:
        base = screen.headings[0] if screen.headings else screen.path
        if base.strip().lower() == screen.trigger_label.strip().lower():
            return base[:60]
        return f"{base} › {screen.trigger_label}"[:60]
    heading = _main_heading(screen)
    if heading:
        return heading[:60]
    return (screen.title or screen.path).split("|")[0].split("–")[0].strip()[:60]


def _main_heading(screen: Screen) -> str:
    """First heading that is specific to this screen (site-wide taglines repeat on every page)."""
    return next((h for h in screen.headings if h and len(h) <= 80), "")


def functionality_for(screen: Screen) -> str:
    fields = [e for e in screen.elements if e.kind in ("input", "textarea") and not e.global_nav]
    has_password = any(e.input_type == "password" for e in fields)
    action = (next((e.form_action for e in fields if e.form_action), "") or "").lower()
    if screen.via:
        return "Filter" if screen.via.get("kind") == "filter" else "Search"
    if screen.setup or any(e.writes and e.kind == "link" for e in screen.elements if not e.global_nav):
        return "Cart"
    labels = " ".join(f"{e.label} {e.form_action or ''}" for e in fields).lower()
    if has_password and re.search(r"first.?name|last.?name|confirm|register|sign.?up|create", labels):
        return "Registration"
    if has_password:
        return "Login"
    if "recover" in action or "reset" in action or "forgot" in action:
        return "Password reset"
    if any(e.writes and e.kind == "button" and not e.global_nav for e in screen.elements) or \
            any(e.disabled and e.kind == "button" for e in screen.elements):
        return "Product details"
    if screen.error:
        return "Error handling"
    if screen.kind == "state":
        return "UI states"
    return screen_name(screen)


# ---- data ------------------------------------------------------------------------------
def sample_value(el: Element) -> str:
    t = (el.input_type or "").lower()
    value = {
        "email": "qa.tester@example.com", "number": "1", "tel": "5551234567",
        "url": "https://example.com", "date": "2026-01-15",
    }.get(t, "Test value")
    if el.min_length and len(value) < el.min_length:
        value = value + " " + "x" * (el.min_length - len(value))
    if el.max_length and len(value) > el.max_length:
        value = value[: el.max_length]
    return value


def secret_env_for(el: Element) -> str:
    base = "".join(c if c.isalnum() else "_" for c in el.label.upper()).strip("_") or "SECRET"
    return f"AUTOTEST_{base}"[:48]


def _goto(screen: Screen) -> TestStep:
    return TestStep(action="goto", screen_id=screen.id)


def _case(title, category, steps, expected, *, priority="", functionality="", evidence="", pre=None, data=None,
          objective="", severity=""):
    return TestCaseDraft(title=title, category=category, priority=priority, steps=steps, expected_result=expected,
                         functionality=functionality, evidence=evidence, preconditions=pre or [], test_data=data or [],
                         objective=objective, severity=severity)


def pattern_violation(pattern: str) -> str | None:
    """A value that does NOT match an HTML pattern attribute (implicitly anchored), checked with Python's re.
    None when no candidate is provably outside the pattern or the pattern cannot be compiled."""
    try:
        rx = re.compile(f"^(?:{pattern})$")
    except re.error:
        return None
    for candidate in ("!!", "a b", "@@@", "0", "abc", "ABC-123", "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"):
        if not rx.match(candidate):
            return candidate
    return None


def _num(value: float) -> str:
    return f"{value:g}"


def _counter(screen: Screen) -> Element | None:
    """A global element showing a number (e.g. 'Cart (0)'): the state oracle for writes."""
    return next((e for e in screen.elements if e.global_nav and _COUNTER.search(e.label or "")
                 and e.locator.name_pattern), None)


def _forms(screen: Screen) -> dict[str, list[Element]]:
    groups: dict[str, list[Element]] = {}
    for e in screen.elements:
        if e.global_nav or e.kind == "link" or (e.kind == "button" and not e.form_action):
            continue
        groups.setdefault(e.form_action or "", []).append(e)  # "" = fields outside any form
    return groups


# ---- per-screen design -----------------------------------------------------------------
def cases_for_screen(screen: Screen, start_screen_id: str, screens: list[Screen] | None = None,
                     max_cases: int = MAX_CASES_PER_SCREEN) -> list[TestCaseDraft]:
    screens = screens or [screen]
    name = screen.name or screen_name(screen)
    func = functionality_for(screen)
    cases: list[TestCaseDraft] = []
    if screen.error:
        return [_case(f"{screen.path} loads without an error", "error_handling", [_goto(screen)],
                      "The page responds with a success status (< 400).", priority="P", functionality="Error handling",
                      evidence=f"A link to {screen.path} was found; exploration received {screen.error}.")]

    # 1. the screen opens and shows its own heading (a state's heading counts only if the page did not show it
    # before the action that opened the state: otherwise the check passes even when nothing opened)
    heading = _main_heading(screen)
    parent = next((s for s in screens if s.id == screen.parent_id), None) if screen.kind == "state" else None
    if heading and parent is not None and _norm(heading) in _text_corpus([parent]):
        heading = ""
    load = [_goto(screen)] + ([TestStep(action="expect_text", value=heading)] if heading else [])
    if len(load) > 1:
        cases.append(_case(f"{name} screen opens", "positive", load,
                           f"The screen opens and shows '{heading}'.",
                           priority="P" if screen.id == start_screen_id or screen.setup or screen.via else "",
                           functionality=func, evidence=f"Heading '{heading}' observed at {screen.path}."))

    counter = _counter(screen)
    if counter and screen.id == start_screen_id:
        number = _COUNTER.search(counter.label).group()
        cases.append(_case(f"'{counter.label}' starts at {number} in a new session", "state_transition",
                           [_goto(screen), TestStep(action="expect_number", element_id=counter.id, value=f"={number}")],
                           f"A fresh session shows {number} in '{counter.label}'.", functionality="Cart",
                           evidence=f"'{counter.label}' observed in a fresh browser session."))

    # 2. UI state: opening it shows its content; a close control hides it again
    if screen.kind == "state" and screen.entry:
        # The marker must be something the click revealed: an element already on the parent page would be
        # visible whether or not the click worked.
        parent = next((s for s in screens or [] if s.id == screen.parent_id), None)
        before = {(e.kind, (e.label or "").strip().casefold()) for e in parent.elements} if parent else set()
        revealed = [e for e in screen.elements if not e.global_nav and not e.destructive
                    and (e.kind, (e.label or "").strip().casefold()) not in before]
        marker = next((e for e in revealed if e.kind in ("input", "textarea", "select")), None) or \
            next(iter(revealed), None)
        if marker:
            cases.append(_case(f"'{screen.trigger_label}' shows {marker.label or marker.kind}", "state_transition",
                               [_goto(screen), TestStep(action="expect_visible", element_id=marker.id)],
                               f"After clicking '{screen.trigger_label}', '{marker.label}' is visible.",
                               priority="P", functionality=func,
                               evidence=f"Clicking '{screen.trigger_label}' on {screen.parent_id} revealed it."))
            closer = next((e for e in screen.elements if e.kind == "button" and not e.writes and not e.destructive
                           and re.search(r"(?i)\b(close|cancel|dismiss|back)\b", e.label or "")), None)
            if closer and closer.id != marker.id:
                cases.append(_case(f"'{closer.label}' closes '{screen.trigger_label}'", "state_transition",
                                   [_goto(screen), TestStep(action="click", element_id=closer.id),
                                    TestStep(action="expect_hidden", element_id=marker.id)],
                                   f"'{marker.label}' is no longer visible after '{closer.label}'.",
                                   functionality=func, evidence="Close control observed in the opened state."))

    # 3. forms: browser-enforced validation (never assumes server rules)
    for action, fields in _forms(screen).items():
        inputs = [e for e in fields if e.kind in ("input", "textarea")]
        for el in inputs:
            if el.sensitive or el.disabled or el.readonly:  # nothing can be typed into a read-only field
                continue
            if el.required:
                cases.append(_case(f"{el.label} is required", "empty_input",
                                   [_goto(screen), TestStep(action="fill", element_id=el.id, value=""),
                                    TestStep(action="expect_invalid", element_id=el.id)],
                                   f"Leaving '{el.label}' empty marks the field invalid.", priority="P",
                                   functionality=func, evidence=f"'{el.label}' has the required attribute."))
            if (el.input_type or "") == "email":
                cases.append(_case(f"{el.label} rejects a malformed email", "invalid_input",
                                   [_goto(screen), TestStep(action="fill", element_id=el.id, value="not-an-email"),
                                    TestStep(action="expect_invalid", element_id=el.id)],
                                   "The browser marks 'not-an-email' invalid (type=email).", priority="P",
                                   functionality=func, evidence=f"'{el.label}' is an input of type=email.",
                                   data=["not-an-email"]))
                cases.append(_case(f"{el.label} accepts a well-formed email", "positive",
                                   [_goto(screen), TestStep(action="fill", element_id=el.id, value="qa.tester@example.com"),
                                    TestStep(action="expect_valid", element_id=el.id)],
                                   "A well-formed address passes the field's validation.", functionality=func,
                                   evidence=f"'{el.label}' is an input of type=email.", data=["qa.tester@example.com"]))
                if not el.required:
                    cases.append(_case(f"{el.label} is optional in the browser (no required attribute)", "empty_input",
                                       [_goto(screen), TestStep(action="fill", element_id=el.id, value=""),
                                        TestStep(action="expect_valid", element_id=el.id)],
                                       "An empty value passes browser validation; any check happens on the server.",
                                       functionality=func, evidence=f"'{el.label}' has no required attribute."))
            if el.min_length and el.min_length > 1:
                short, exact = "a" * (el.min_length - 1), "a" * el.min_length
                cases.append(_case(f"{el.label} minimum length boundary ({el.min_length})", "boundary",
                                   [_goto(screen), TestStep(action="fill", element_id=el.id, value=short),
                                    TestStep(action="expect_invalid", element_id=el.id),
                                    TestStep(action="fill", element_id=el.id, value=exact),
                                    TestStep(action="expect_valid", element_id=el.id)],
                                   f"{el.min_length - 1} characters are rejected; {el.min_length} are accepted.",
                                   priority="P", functionality=func, evidence=f"minlength={el.min_length} observed."))
            bad = pattern_violation(el.pattern) if el.pattern else None
            if bad is not None:
                cases.append(_case(f"{el.label} rejects '{bad}', which does not match its pattern", "invalid_input",
                                   [_goto(screen), TestStep(action="fill", element_id=el.id, value=bad),
                                    TestStep(action="expect_invalid", element_id=el.id)],
                                   f"'{bad}' does not match the pattern {el.pattern!r}, so the field is invalid.",
                                   functionality=func, evidence=f"pattern={el.pattern!r} observed; '{bad}' checked "
                                   "against it before generating the case.", data=[bad]))
            if (el.input_type or "") == "number" and not el.writes:
                cases += _number_boundaries(screen, el, func)

        cases += _auth_negatives(screen, fields, func, screens)

    # 4. accessibility: form controls that were located without their accessible name must still expose one
    cases += _accessible_names(screen, func)

    # 5. disabled controls (e.g. sold out)
    for el in screen.elements:
        if el.kind == "button" and el.disabled and not el.global_nav:
            cases.append(_case(f"'{el.label}' is disabled", "negative",
                               [_goto(screen), TestStep(action="expect_disabled", element_id=el.id)],
                               f"'{el.label}' cannot be used: the control is disabled.", priority="P",
                               functionality=func, evidence=f"'{el.label}' was observed disabled."))

    # 6. state-changing actions verified through a global counter
    cases += _write_cases(screen, func, screens)

    # 7. navigation: global links once (start screen), content links once per destination template
    by_id = {s.id: s for s in screens}
    seen_targets: set[str] = set()
    for el in screen.elements:
        tgt = el.target_screen_id
        if el.kind != "link" or not tgt or tgt == screen.id or el.destructive or el.writes or tgt not in by_id:
            continue
        if (el.global_nav and screen.id != start_screen_id) or screen.setup:
            continue  # global links are tested once; write states are not re-tested for navigation
        if template_sibling(el, by_id[tgt]):
            continue  # another item of the same template (e.g. product 2 while product 1 was explored)
        template = by_id[tgt].template or tgt
        if template in seen_targets:
            continue
        seen_targets.add(template)
        target = by_id[tgt]
        steps = [_goto(screen), TestStep(action="click", element_id=el.id), TestStep(action="expect_url", screen_id=tgt)]
        heading = _main_heading(target)
        source_text = {h.strip().casefold() for h in screen.headings}
        content = heading and heading.strip().casefold() not in source_text
        if content:  # the URL alone would also match an error page: check the destination's own heading
            steps.append(TestStep(action="expect_text", value=heading))
        cases.append(_case(f"'{el.label}' opens {target.name or target.path}", "navigation", steps,
                           f"Clicking '{el.label}' opens {target.path}" +
                           (f" and shows its heading '{heading}'." if content else "."),
                           priority="P" if el.global_nav else "", functionality="Navigation",
                           evidence=f"Link '{el.label}' -> {target.path} followed during exploration."))
    return cases if screen.id == start_screen_id else cases[:max_cases]


def _number_boundaries(screen: Screen, el: Element, func: str) -> list[TestCaseDraft]:
    """Observed min/max of a number field: the limit itself is valid, one step beyond it is invalid."""
    out = []
    for limit, beyond, word in ((el.min_value, -1, "minimum"), (el.max_value, 1, "maximum")):
        if limit is None:
            continue
        inside, outside = _num(limit), _num(limit + beyond)
        out.append(_case(f"{el.label} {word} boundary: {inside} accepted, {outside} rejected", "boundary",
                         [_goto(screen), TestStep(action="fill", element_id=el.id, value=outside),
                          TestStep(action="expect_invalid", element_id=el.id),
                          TestStep(action="fill", element_id=el.id, value=inside),
                          TestStep(action="expect_valid", element_id=el.id)],
                         f"{outside} is outside the {word} ({inside}) and is invalid; {inside} itself is valid.",
                         functionality=func, evidence=f"type=number with {word[:3]}={inside} observed.",
                         data=[outside, inside]))
    return out


def _accessible_names(screen: Screen, func: str) -> list[TestCaseDraft]:
    """Fields found by CSS / placeholder / test id (not by an accessible name) are checked for one.
    A field located by its label or role name trivially has a name, so it is not checked. Icon-only controls
    (an <i> or <span> clicked like a button) are checked too: their name in the report came from the icon's class,
    which a screen reader cannot read."""
    icons = [e for e in screen.elements if e.icon_only and not e.global_nav]
    out = []
    if icons:
        names = ", ".join(f"'{e.label}'" for e in icons[:5])
        out.append(_case(f"Icon-only controls on {screen.name or screen.path} expose accessible names ({names})",
                         "accessibility",
                         [_goto(screen), *(TestStep(action="expect_accessible_name", element_id=e.id) for e in icons[:8])],
                         f"Each listed icon control has a non-empty accessible name ({names}).",
                         functionality="Accessibility", severity="minor",
                         objective="Verify that icon-only controls can be identified by assistive technology (WCAG 1.1.1, 4.1.2).",
                         evidence="These controls show only an icon and are clicked like buttons; their names here "
                                  "come from the icon's CSS class, not from the page."))
    fields = [e for e in screen.elements if e.kind in ("input", "textarea", "select") and not e.global_nav
              and not e.disabled and e.locator.strategy not in ("role", "label")]
    if not fields:
        return out
    names = ", ".join(f"'{e.label or e.locator.value}'" for e in fields[:5])
    return out + [_case(f"Form fields on {screen.name or screen.path} expose accessible names ({names})", "accessibility",
                  [_goto(screen), *(TestStep(action="expect_accessible_name", element_id=e.id) for e in fields[:8])],
                  f"Each listed field has a non-empty accessible name, so screen readers can announce it ({names}).",
                  functionality="Accessibility", severity="minor",
                  objective="Verify that form fields can be identified by assistive technology (WCAG 1.3.1, 4.1.2).",
                  evidence="These fields could not be located by a label or role name during exploration.")]


def _auth_negatives(screen: Screen, fields: list[Element], func: str, screens: list[Screen]) -> list[TestCaseDraft]:
    """Sign-in / registration forms without browser validation: submitting bad input must leave the
    user signed out. Oracle: the global sign-in link is still shown. These submit a POST, so they run
    only in approved write mode; in read-only mode they are reported as blocked."""
    password = next((e for e in fields if e.input_type == "password"), None)
    submit = next((e for e in fields if e.kind == "button" and e.writes and not e.destructive and not e.disabled), None)
    signin = next((e for e in screen.elements if e.global_nav and e.kind == "link" and _LOGIN_LINK.search(e.label or "")),
                  None)
    if not password or not submit or not signin:
        return []
    email = next((e for e in fields if (e.input_type or "") == "email"), None)
    others = [e for e in fields if e.kind in ("input", "textarea") and e not in (password, email)]
    oracle = TestStep(action="expect_visible", element_id=signin.id)
    expected = f"The user is not signed in: '{signin.label}' is still shown."
    evidence = (f"{func} form posts to {submit.form_action}; '{signin.label}' is shown to signed-out users. "
                "The server's error message was never observed, so it is not asserted.")
    pre = ["Approved write mode with this form's path in the write scope.", "No user is signed in."]

    def fill_all(email_value, password_env_or_empty, extra=""):
        steps = [_goto(screen)]
        for o in others:
            steps.append(TestStep(action="fill", element_id=o.id, value=extra))
        if email:
            steps.append(TestStep(action="fill", element_id=email.id, value=email_value))
        if password_env_or_empty:
            steps.append(TestStep(action="fill", element_id=password.id, secret_env=password_env_or_empty))
        else:
            steps.append(TestStep(action="fill", element_id=password.id, value=""))
        return steps + [TestStep(action="click", element_id=submit.id), oracle]

    out = [
        _case(f"{func}: submitting all fields empty does not sign in", "empty_input",
              fill_all("", ""), expected, priority="P", functionality=func, evidence=evidence, pre=pre),
        _case(f"{func}: empty password does not sign in", "empty_input",
              fill_all("qa.tester@example.com", ""), expected, priority="P", functionality=func, evidence=evidence,
              pre=pre, data=["qa.tester@example.com"]),
        _case(f"{func}: unknown account with a wrong password does not sign in", "negative",
              fill_all("unknown.user@example.com", "AUTOTEST_WRONG_PASSWORD", "Test"), expected, priority="P",
              functionality=func, evidence=evidence, pre=pre + ["AUTOTEST_WRONG_PASSWORD holds any wrong password."],
              data=["unknown.user@example.com", "AUTOTEST_WRONG_PASSWORD (env)"]),
    ]
    if email:
        out.append(_case(f"{func}: empty email does not sign in", "empty_input",
                         fill_all("", "AUTOTEST_WRONG_PASSWORD", "Test"), expected, functionality=func,
                         evidence=evidence, pre=pre, data=["AUTOTEST_WRONG_PASSWORD (env)"]))
    return out


def _write_cases(screen: Screen, func: str, screens: list[Screen]) -> list[TestCaseDraft]:
    counter = _counter(screen)
    if not counter:
        return []
    count_label = re.sub(r"\s*\(?\d+\)?", "", counter.label).strip() or counter.label
    out: list[TestCaseDraft] = []
    pre = ["Approved write mode with the action's path in the write scope.", "A new browser session (empty state)."]
    # Only a control that observably targets the cart can be expected to change the cart count: a login or
    # registration submit also 'writes', but nothing observed says it adds an item.
    action = next((e for e in screen.elements if e.kind == "button" and e.writes and not e.global_nav
                   and not e.disabled and not e.destructive and _CART_ACTION.search(
                       f"{e.label} {urlsplit(e.form_action or '').path}")), None)
    if action and not screen.setup:
        ev = (f"'{action.label}' submits to {action.form_action}; '{counter.label}' is shown on every page. "
              "The count is compared with its value when the case starts.")
        out.append(_case(f"'{action.label}' increases '{count_label}' by 1", "functional",
                         [_goto(screen), TestStep(action="click", element_id=action.id),
                          TestStep(action="expect_number", element_id=counter.id, value="+1")],
                         f"'{count_label}' shows one more item than before.", priority="P", functionality="Cart",
                         evidence=ev, pre=pre))
        out.append(_case(f"'{action.label}' twice increases '{count_label}' by 2", "boundary",
                         [_goto(screen), TestStep(action="click", element_id=action.id), _goto(screen),
                          TestStep(action="click", element_id=action.id),
                          TestStep(action="expect_number", element_id=counter.id, value="+2")],
                         f"Adding the same item twice counts both: '{count_label}' shows two more.",
                         functionality="Cart", evidence=ev, pre=pre))
        variant = next((e for e in screen.elements if e.kind == "select" and len(e.options) > 1 and not e.disabled), None)
        if variant:
            out.append(_case(f"'{action.label}' with '{variant.options[-1]}' selected", "functional",
                             [_goto(screen), TestStep(action="select", element_id=variant.id, value=variant.options[-1]),
                              TestStep(action="click", element_id=action.id),
                              TestStep(action="expect_number", element_id=counter.id, value="+1")],
                             f"The '{variant.options[-1]}' variant is added: '{count_label}' shows one more.",
                             functionality="Cart", evidence=ev, pre=pre, data=[variant.options[-1]]))
        other = next((s for s in screens if s.id != screen.id and not s.setup and s.kind == "page" and any(
            e.kind == "button" and e.writes and not e.global_nav and not e.disabled and not e.destructive
            and e.form_action == action.form_action for e in s.elements)), None)
        if other:
            other_action = next(e for e in other.elements if e.kind == "button" and e.writes and not e.global_nav
                                and not e.disabled and not e.destructive and e.form_action == action.form_action)
            out.append(_case(f"Items from two different pages are both counted", "integration",
                             [_goto(screen), TestStep(action="click", element_id=action.id), _goto(other),
                              TestStep(action="click", element_id=other_action.id),
                              TestStep(action="expect_number", element_id=counter.id, value="+2")],
                             f"'{count_label}' counts the item from {screen.path} and the one from {other.path}.",
                             priority="P", functionality="Cart", evidence=ev, pre=pre))
        home = next((s for s in screens if s.kind == "page" and not s.error and s.id != screen.id and not s.via), None)
        if home:
            out.append(_case(f"'{count_label}' keeps the item after navigating and reloading", "state_transition",
                             [_goto(screen), TestStep(action="click", element_id=action.id), _goto(home),
                              TestStep(action="expect_number", element_id=counter.id, value="+1"),
                              TestStep(action="reload"),
                              TestStep(action="expect_number", element_id=counter.id, value="+1")],
                             f"The added item is still counted on {home.path} and after a reload.",
                             functionality="Cart", evidence=ev, pre=pre))

    if screen.setup:  # a page reached after an approved write, e.g. the cart with one item
        number = _COUNTER.search(counter.label).group()
        out.append(_case(f"'{count_label}' shows {number} after the setup action", "state_transition",
                         [_goto(screen), TestStep(action="expect_number", element_id=counter.id, value=f"={number}")],
                         f"'{counter.label}' is shown after '{screen.trigger_label.removeprefix('after ')}'.",
                         priority="P", functionality="Cart",
                         evidence=f"Observed '{counter.label}' on {screen.path} after the setup action.", pre=pre))
        qty = next((e for e in screen.elements if e.kind == "input" and not e.global_nav and not e.disabled
                    and (e.input_type in ("number", "text", None)) and e.form_action), None)
        update = next((e for e in screen.elements if e.kind == "button" and e.writes and not e.destructive and qty
                       and e.form_action == qty.form_action and not e.disabled), None)
        if qty and update:
            out.append(_case(f"Changing '{qty.label}' to 3 updates '{count_label}'", "functional",
                             [_goto(screen), TestStep(action="fill", element_id=qty.id, value="3"),
                              TestStep(action="click", element_id=update.id),
                              TestStep(action="expect_number", element_id=counter.id, value="+2")],
                             f"The quantity becomes 3, so '{count_label}' grows by 2.", priority="P",
                             functionality="Cart", evidence=f"Quantity field and '{update.label}' observed.",
                             pre=pre, data=["3"]))
            out.append(_case(f"Setting '{qty.label}' to 0 removes the item", "boundary",
                             [_goto(screen), TestStep(action="fill", element_id=qty.id, value="0"),
                              TestStep(action="click", element_id=update.id),
                              TestStep(action="expect_number", element_id=counter.id, value=f"-{number}")],
                             f"With quantity 0 the line is removed and '{count_label}' drops to 0.",
                             functionality="Cart", evidence=f"Quantity field and '{update.label}' observed.",
                             pre=pre, data=["0"]))
            if qty.input_type == "number" and qty.min_value is not None:
                below = f"{qty.min_value - 1:g}"
                out.append(_case(f"'{qty.label}' rejects a quantity below its minimum", "invalid_input",
                                 [_goto(screen), TestStep(action="fill", element_id=qty.id, value=below),
                                  TestStep(action="expect_invalid", element_id=qty.id)],
                                 f"{below} is below the field's minimum ({qty.min_value:g}) and is invalid.",
                                 functionality="Cart", evidence=f"type=number with min={qty.min_value:g} observed.",
                                 pre=pre, data=[below]))
        remove = next((e for e in screen.elements if e.writes and not e.destructive and not e.global_nav
                       and (e.kind == "link" or re.search(r"(?i)remove", e.label or ""))), None)
        if remove:
            out.append(_case(f"'{remove.label}' removes the item", "functional",
                             [_goto(screen), TestStep(action="click", element_id=remove.id),
                              TestStep(action="expect_number", element_id=counter.id, value=f"-{number}")],
                             f"The line is removed and '{count_label}' drops by {number}.", priority="P",
                             functionality="Cart", evidence=f"'{remove.label}' links to a state-changing URL.",
                             pre=pre))
    return out


def search_cases(screens: list[Screen], start_screen_id: str) -> list[tuple[str, TestCaseDraft]]:
    """Search from the start screen's search box (else the screen where the form was found), for each
    discovered results / no-results screen."""
    by_id = {s.id: s for s in screens}
    out: list[tuple[str, TestCaseDraft]] = []
    for res in screens:
        if not res.via or res.via.get("kind") == "filter":
            continue
        start = by_id.get(start_screen_id)
        source = by_id.get(res.via.get("from_screen") or "")
        if not start or not any(e.form_method == "get" and (e.form_action or "").endswith(res.via["form_action"])
                                for e in start.elements):
            start = source  # the search box is not on the start screen: search from where it was found
        if not start:
            continue
        field = next((e for e in start.elements if e.kind == "input" and e.form_method == "get"
                      and (e.form_action or "").endswith(res.via["form_action"])), None)
        submit = next((e for e in start.elements if e.kind == "button" and e.form_method == "get"
                       and field and e.form_action == field.form_action), None)
        if not field or not submit:
            continue
        steps = [_goto(start), TestStep(action="fill", element_id=field.id, value=res.via["value"]),
                 TestStep(action="click", element_id=submit.id), TestStep(action="expect_url", screen_id=res.id)]
        if res.via.get("kind") == "results":
            hit = next((e for e in res.elements if e.kind == "link" and not e.global_nav
                        and res.via["value"].split()[0] in (e.label or "").casefold()), None)
            if not hit:
                continue
            steps.append(TestStep(action="expect_visible", element_id=hit.id))
            out.append((res.id, _case(f"Search for '{res.via['value']}' lists '{hit.label}'", "functional", steps,
                                      f"The results page lists '{hit.label}'.", priority="P", functionality="Search",
                                      evidence=f"Searching '{res.via['value']}' returned '{hit.label}' during exploration.",
                                      data=[res.via["value"]])))
        else:
            line = next((ln.split(":", 1)[-1].strip().strip('"') for ln in res.aria_snapshot.splitlines()
                         if res.via["value"] in ln and ":" in ln), None)
            if not line or len(line) > 120:
                continue
            steps.append(TestStep(action="expect_text", value=line))
            out.append((res.id, _case("Search with no matches says so", "negative", steps,
                                      f"The page shows '{line}'.", functionality="Search",
                                      evidence="A query that matches nothing was searched during exploration.",
                                      data=[res.via["value"]])))
    return out


def filter_cases(screens: list[Screen]) -> list[tuple[str, TestCaseDraft]]:
    """For each discovered filter result: choose the option on the source screen, apply, and check that the
    result screen keeps an item that matched and no longer shows an item the unfiltered screen listed.
    Only differences observed during exploration are used; a filter whose result looked the same as the
    unfiltered page (e.g. a sort order) gets no case, because nothing observed could tell pass from fail."""
    by_id = {s.id: s for s in screens}
    out: list[tuple[str, TestCaseDraft]] = []
    for res in screens:
        via = res.via or {}
        source = by_id.get(via.get("from_screen") or "")
        if via.get("kind") != "filter" or not source or res.error:
            continue
        select = next((e for e in source.elements if e.kind == "select" and e.form_method == "get"
                       and (e.form_action or "").endswith(via["form_action"]) and via["value"] in e.options), None)
        submit = next((e for e in source.elements if select and e.kind == "button" and e.form_method == "get"
                       and e.form_action == select.form_action and not e.disabled), None)
        if not select or not submit:
            continue
        content = lambda s: [e for e in s.elements if e.kind == "link" and not e.global_nav and e.label]  # noqa: E731
        kept = {e.label for e in content(res)}
        removed = [e.label for e in content(source) if e.label not in kept]
        stay = next((e for e in content(res) if e.label in {x.label for x in content(source)}), None)
        if not removed or not stay:
            continue
        steps = [_goto(source), TestStep(action="select", element_id=select.id, value=via["value"]),
                 TestStep(action="click", element_id=submit.id), TestStep(action="expect_url", screen_id=res.id),
                 TestStep(action="expect_visible", element_id=stay.id),
                 TestStep(action="expect_no_text", value=removed[0])]
        out.append((res.id, _case(f"Filter '{select.label}: {via['value']}' hides '{removed[0]}'", "functional", steps,
                                  f"With '{via['value']}' applied the list keeps '{stay.label}' and no longer shows "
                                  f"'{removed[0]}'.", priority="P", functionality="Filter",
                                  evidence=f"Exploration loaded the '{via['value']}' result: '{removed[0]}' was listed "
                                           f"before and absent after.", data=[via["value"]])))
    return out


# ---- full coverage: one case per observed control effect -----------------------------------
_FILTER_KINDS = ("checkbox", "radio", "select", "slider")


def effect_cases(screens: list[Screen]) -> list[tuple[str, TestCaseDraft]]:
    """Every control whose effect was observed during full-coverage exploration (a button, checkbox,
    dropdown option, slider key or field input) gets a case that repeats exactly that action and checks
    exactly what changed: text that appeared, text that disappeared, or a field value the page changed.
    Controls whose effect was not observed, or that tried to write to the server, get no such case."""
    by_id = {s.id: s for s in screens}
    out: list[tuple[str, TestCaseDraft]] = []
    for st in screens:
        parent = by_id.get(st.parent_id or "")
        if st.kind != "state" or len(st.entry) != 1 or parent is None or st.setup:
            continue
        if parent.kind == "state" and not _chain_ok(parent, by_id):
            continue
        if not (st.appeared or st.disappeared or st.value_changes or st.order):
            continue
        el = next((e for e in parent.elements if e.id == st.entry[0]), None)
        if el is None or el.writes or el.destructive or el.disabled:
            continue
        action, value = st.trigger_action, st.trigger_value
        if action == "select":
            act = [TestStep(action="select", element_id=el.id, value=value)]
            what = f"choosing '{value}' in '{el.label}'"
        elif action == "press":
            act = [TestStep(action="press", element_id=el.id, value=value)]
            what = f"pressing {value} on '{el.label}'"
        elif action == "drag":
            target = next((e for e in parent.elements if e.id == value), None)
            if target is None:
                continue
            act = [TestStep(action="drag", element_id=el.id, other=target.id)]
            what = f"dragging '{el.label}' onto '{target.label}'"
            value = None  # the target is an element, not test data
        elif action == "upload":
            act = [TestStep(action="upload", element_id=el.id, value=value)]
            what = f"choosing the file {value} in '{el.label}'" + \
                (" (a type the field does not accept)" if value == samples.WRONG_TYPE else "")
        elif action == "fill":
            act = [TestStep(action="fill", element_id=el.id, value=value or ""),
                   TestStep(action="blur", element_id=el.id)]
            what = f"leaving '{el.label}' empty" if not value else f"entering '{value}' in '{el.label}'"
        elif st.fills:  # a step of a multi-step form, filled with harmless values, then "Next"
            filled = [next((e for e in parent.elements if e.id == fid), None) for fid in st.fills]
            if None in filled:
                continue
            act = [TestStep(action="check", element_id=f.id) if f.kind == "checkbox" else
                   TestStep(action="select" if f.kind == "select" else "fill", element_id=f.id, value=v)
                   for f, v in zip(filled, st.fills.values())]
            act.append(TestStep(action="click", element_id=el.id))
            names = ", ".join(f"'{f.label}'" for f in filled[:3]) + (" ..." if len(filled) > 3 else "")
            what = f"filling {names} and clicking '{el.label}'"
            value = None
        else:
            act = [TestStep(action="click", element_id=el.id)]
            what = f"{'ticking' if el.kind in ('checkbox', 'radio') else 'clicking'} '{el.label}'"
        if parent.kind == "state":  # reached by repeating the actions that showed the parent first
            what = f"{what} (after {_chain_text(parent, by_id)})"
        appeared = [t for t in st.appeared if evidence_text(t)]
        background = background_values(by_id, parent.id)
        els = {e.id: e for e in st.elements}
        changes = {k: v for k, v in st.value_changes.items()
                   if k in els and (_identity(els[k]), v) not in background}
        if not (appeared or st.disappeared or changes or st.order):
            continue
        checks: list[TestStep] = [TestStep(action="expect_text", value=t) for t in appeared[:2]]
        checks += [TestStep(action="expect_no_text", value=t) for t in st.disappeared[:1]]
        for eid, v in list(changes.items())[:1]:
            changed = next((e for e in st.elements if e.id == eid), None)
            if changed and changed.kind in ("input", "textarea", "select"):
                checks.append(TestStep(action="expect_value", element_id=eid, value=v))
        checks += [TestStep(action="expect_order", value=a, other=b) for a, b in st.order[:1]]
        if not checks:
            continue
        if action == "upload":
            category = "invalid_input" if value == samples.WRONG_TYPE else "functional"
            func = functionality_for(parent)
        elif action == "fill":
            category = "empty_input" if not value else "invalid_input"
            func = functionality_for(parent)
        elif el.kind in _FILTER_KINDS and not st.fills:
            category, func = "functional", "Filter & sort"
        else:
            category, func = "state_transition", functionality_for(parent)
        shown = [f"shows '{t}'" for t in appeared[:2]] + [f"hides '{t}'" for t in st.disappeared[:1]] + \
            [f"sets '{next((e.label for e in st.elements if e.id == k), k)}' to {v!r}"
             for k, v in list(changes.items())[:1]] + \
            [f"shows '{a}' before '{b}'" for a, b in st.order[:1]]
        title = f"{what[0].upper()}{what[1:]} {' and '.join(shown)}"[:200]
        out.append((parent.id, _case(
            title, category, [_goto(parent), *act, *checks],
            f"After {what}, the page {', '.join(shown)}.",
            functionality=func,
            evidence=f"Observed during full-coverage exploration on {parent.path}: after {what}, "
                     + "; ".join(shown) + ".",
            data=[value] if value else None,
        )))
    out += _toggle_cases(screens, by_id)
    return out


def _chain_ok(state: Screen, by_id: dict[str, Screen]) -> bool:
    """Every state from the page to `state` was reached by a control of its own parent (not a collapse/expand
    replay), so a test can repeat the same actions to get there."""
    s = state
    while s.kind == "state":
        parent = by_id.get(s.parent_id or "")
        if parent is None or len(s.entry) != 1 or s.setup \
                or not any(e.id == s.entry[0] for e in parent.elements):
            return False
        s = parent
    return True


def _chain_text(state: Screen, by_id: dict[str, Screen]) -> str:
    parts = []
    s = state
    while s.kind == "state":
        verb = "filling the form and clicking" if s.fills else {
            "select": "choosing", "fill": "entering a value in", "press": "pressing a key on",
            "upload": "choosing a file in", "drag": "dragging"}.get(s.trigger_action, "clicking")
        parts.append(f"{verb} '{s.trigger_label}'")
        s = by_id[s.parent_id]
    return " then ".join(reversed(parts))


def _toggle_cases(screens: list[Screen], by_id: dict[str, Screen]) -> list[tuple[str, TestCaseDraft]]:
    """Collapse / expand: a control whose second click removed what its first click showed (observed)."""
    out: list[tuple[str, TestCaseDraft]] = []
    for again in screens:
        first = by_id.get(again.parent_id or "")
        page = by_id.get(first.parent_id or "") if first else None
        if (again.kind != "state" or not again.disappeared or not first or first.kind != "state" or not page
                or page.kind != "page" or first.entry != again.entry or len(again.entry) != 1):
            continue
        el = next((e for e in page.elements if e.id == again.entry[0]), None)
        if el is None or el.writes or el.destructive or el.disabled:
            continue
        text = again.disappeared[0]
        click = TestStep(action="click", element_id=el.id)
        out.append((page.id, _case(
            f"Clicking '{el.label}' again hides '{text}' (collapse / expand)"[:200], "state_transition",
            [_goto(page), click, TestStep(action="expect_text", value=text), click,
             TestStep(action="expect_no_text", value=text)],
            f"The first click on '{el.label}' shows '{text}'; the second click hides it again.",
            functionality=functionality_for(page),
            evidence=f"Observed during full-coverage exploration on {page.path}: clicking '{el.label}' showed "
                     f"'{text}' and clicking it again removed it.",
        )))
    return out
