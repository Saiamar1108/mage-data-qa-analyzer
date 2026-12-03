"""Deterministic fallback: screen naming and rule-based test cases.

Used when Gemini is not configured or fails for a screen, so the pipeline always completes.
"""

from __future__ import annotations

from .models import Element, Screen, TestCaseDraft, TestStep

MAX_CASES_PER_SCREEN = 8


def screen_name(screen: Screen) -> str:
    if screen.error:
        return f"{screen.path} (error)"
    if screen.kind == "state" and screen.trigger_label:
        base = screen.headings[0] if screen.headings else screen.path
        if base.strip().lower() == screen.trigger_label.strip().lower():
            return base[:60]
        return f"{base} › {screen.trigger_label}"[:60]
    if screen.headings:
        return screen.headings[0][:60]
    return (screen.title or screen.path).split("|")[0].strip()[:60]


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


def cases_for_screen(screen: Screen, start_screen_id: str) -> list[TestCaseDraft]:
    name = screen.name or screen_name(screen)
    cases: list[TestCaseDraft] = []
    if screen.error:
        return [TestCaseDraft(
            title=f"{screen.path} loads without an error", category="navigation", priority="P",
            steps=[_goto(screen)], expected_result="The page responds with a success status (< 400).",
        )]

    load_steps = [_goto(screen)]
    if screen.headings:
        load_steps.append(TestStep(action="expect_text", value=screen.headings[0]))
    cases.append(TestCaseDraft(
        title=f"{name} screen loads", category="navigation",
        priority="P" if screen.id == start_screen_id else "",
        steps=load_steps, expected_result=f"The {name} screen opens and shows its main heading.",
    ))

    fields = [e for e in screen.elements if e.kind in ("input", "textarea")]
    for el in fields:
        if el.sensitive:
            continue
        if el.required:
            cases.append(TestCaseDraft(
                title=f"{el.label} is required", category="validation", priority="P",
                steps=[_goto(screen), TestStep(action="fill", element_id=el.id, value=""),
                       TestStep(action="expect_invalid", element_id=el.id)],
                expected_result=f"Leaving '{el.label}' empty marks the field invalid.",
            ))
        if (el.input_type or "") == "email":
            cases.append(TestCaseDraft(
                title=f"{el.label} rejects a malformed email", category="negative", priority="P",
                steps=[_goto(screen), TestStep(action="fill", element_id=el.id, value="not-an-email"),
                       TestStep(action="expect_invalid", element_id=el.id)],
                expected_result="A malformed email address is rejected by validation.",
            ))
        if el.min_length and el.min_length > 1:
            short = "a" * (el.min_length - 1)
            exact = "a" * el.min_length
            cases.append(TestCaseDraft(
                title=f"{el.label} minimum length boundary ({el.min_length})", category="boundary",
                steps=[_goto(screen), TestStep(action="fill", element_id=el.id, value=short),
                       TestStep(action="expect_invalid", element_id=el.id),
                       TestStep(action="fill", element_id=el.id, value=exact),
                       TestStep(action="expect_valid", element_id=el.id)],
                expected_result=f"{el.min_length - 1} characters are rejected; {el.min_length} are accepted.",
            ))

    submit = next((e for e in screen.elements if e.kind == "button" and not e.destructive), None)
    if fields and submit:
        steps = [_goto(screen)]
        for el in fields:
            if el.sensitive:
                steps.append(TestStep(action="fill", element_id=el.id, secret_env=secret_env_for(el)))
            else:
                steps.append(TestStep(action="fill", element_id=el.id, value=sample_value(el)))
        steps += [TestStep(action="expect_valid", element_id=el.id) for el in fields if not el.sensitive]
        steps.append(TestStep(action="click", element_id=submit.id))
        cases.append(TestCaseDraft(
            title=f"Submit {name} form with valid data", category="positive", priority="P",
            steps=steps, expected_result="All fields pass validation and the form submits without errors.",
        ))

    for el in screen.elements:
        if el.kind == "select" and len(el.options) > 1:
            cases.append(TestCaseDraft(
                title=f"Choose '{el.options[-1]}' in {el.label}", category="positive",
                steps=[_goto(screen), TestStep(action="select", element_id=el.id, value=el.options[-1]),
                       TestStep(action="expect_visible", element_id=el.id)],
                expected_result="The option can be selected.",
            ))

    if screen.id == start_screen_id:
        seen_targets: set[str] = set()
        for el in screen.elements:
            tgt = el.target_screen_id
            if el.kind == "link" and tgt and tgt != screen.id and tgt not in seen_targets and not el.destructive:
                seen_targets.add(tgt)
                cases.append(TestCaseDraft(
                    title=f"Navigation link '{el.label}' opens the right screen", category="navigation",
                    steps=[_goto(screen), TestStep(action="click", element_id=el.id),
                           TestStep(action="expect_url", screen_id=tgt)],
                    expected_result=f"Clicking '{el.label}' navigates to {tgt}.",
                ))
        return cases  # the start screen may hold many navigation cases
    return cases[:MAX_CASES_PER_SCREEN]
