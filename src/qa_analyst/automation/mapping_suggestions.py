"""Deterministic, review-only action hints grounded in source step wording."""

from __future__ import annotations

from dataclasses import dataclass
import re

from src.qa_analyst.automation.models import ReadinessAction


@dataclass(frozen=True)
class StepActionSuggestion:
    """A conservative action hint; it contains no locator or invented data."""

    action: ReadinessAction | None
    explanation: str


_RULES: tuple[tuple[ReadinessAction, tuple[re.Pattern[str], ...], str], ...] = (
    (ReadinessAction.NAVIGATE, (
        re.compile(r"\b(navigate|go|visit|open|access|load)\b.*\b(page|screen|site|website|url|application)\b", re.I),
    ), "The source step explicitly describes opening or navigating to a page or site."),
    (ReadinessAction.FILL, (
        re.compile(r"\b(fill|enter|type|input)\b", re.I),
    ), "The source step explicitly describes entering or typing a value; the value itself is not inferred."),
    (ReadinessAction.CHECK, (
        re.compile(r"\b(check|tick|mark)\b.*\bcheckbox\b|\bcheckbox\b.*\b(check|tick|mark)\b", re.I),
    ), "The source step explicitly describes checking a checkbox."),
    (ReadinessAction.UNCHECK, (
        re.compile(r"\b(uncheck|untick|clear)\b.*\bcheckbox\b|\bcheckbox\b.*\b(uncheck|untick|clear)\b", re.I),
    ), "The source step explicitly describes clearing a checkbox."),
    (ReadinessAction.SELECT, (
        re.compile(r"\b(select|choose)\b.*\b(dropdown|option|menu item|list item)\b", re.I),
    ), "The source step explicitly names a selectable option, menu item, or dropdown."),
    (ReadinessAction.CLICK, (
        re.compile(r"\b(click|press|tap)\b", re.I),
    ), "The source step explicitly describes clicking, pressing, or tapping."),
    (ReadinessAction.ASSERT_VALUE, (
        re.compile(r"\b(assert|verify|confirm|check)\b.*\b(value|field value|input value)\b", re.I),
    ), "The source step explicitly asks to verify a field value; the expected value is not inferred."),
    (ReadinessAction.ASSERT_TEXT, (
        re.compile(r"\b(assert|verify|confirm|check)\b.*\b(text|message|label|heading|title|content)\b", re.I),
    ), "The source step explicitly asks to verify displayed text; the expected text is not inferred."),
    (ReadinessAction.ASSERT_VISIBLE, (
        re.compile(r"\b(assert|verify|confirm|check)\b.*\b(visible|visibility|present|displayed|appears)\b", re.I),
    ), "The source step explicitly asks to verify visibility or presence."),
)


def suggest_step_action(source_step: str) -> StepActionSuggestion:
    """Suggest an action only when the wording has one explicit rule match.

    Matching is intentionally lexical and conservative. Multiple action kinds,
    implied verbs, or generic statements are left for human classification.
    """
    if not isinstance(source_step, str) or not source_step.strip():
        return StepActionSuggestion(None, "The source step is empty; add or clarify source information before mapping.")
    matches = [
        (action, explanation)
        for action, patterns, explanation in _RULES
        if any(pattern.search(source_step) for pattern in patterns)
    ]
    actions = {action for action, _ in matches}
    if len(actions) != 1:
        return StepActionSuggestion(
            None,
            "No single supported action is explicit in this source step; review it manually. No workflow is inferred.",
        )
    action = next(iter(actions))
    explanation = next(text for matched, text in matches if matched is action)
    return StepActionSuggestion(action, explanation)
