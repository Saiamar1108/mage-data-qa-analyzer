"""Screen analysis + test-case generation with Gemini, falling back to heuristics per screen."""

from __future__ import annotations

from collections import Counter
from typing import Callable

from . import heuristics
from .ai import AIError, GeminiDesigner
from .models import Screen, TestCase, TestCaseDraft
from .steps import accept_drafts


def generate(
    screens: list[Screen],
    designer: GeminiDesigner | None,
    progress: Callable[[str], None] | None = None,
    stats: dict | None = None,
) -> tuple[list[Screen], list[TestCase], list[str]]:
    """Return (screens with names/purposes, accepted test cases, warnings)."""
    report = progress or (lambda _m: None)
    warnings: list[str] = []
    drafts: list[tuple[str, TestCaseDraft, str]] = []
    start_id = screens[0].id if screens else ""

    for screen in screens:
        screen.name = heuristics.screen_name(screen)
        if designer and not screen.error and screen.elements:
            report(f"Gemini analysing {screen.id} {screen.path}")
            try:
                plan = designer.plan_screen(screen, screens)
                screen.name = plan.screen_name.strip()[:60] or screen.name
                screen.purpose = plan.purpose.strip()[:300]
                drafts += [(screen.id, d, "gemini") for d in plan.test_cases]
                continue
            except AIError as exc:
                warnings.append(f"{screen.id}: Gemini failed ({exc}); used rule-based cases.")
        report(f"Rule-based cases for {screen.id} {screen.path}")
        if not screen.purpose:
            screen.purpose = "Page could not be loaded." if screen.error else ""
        drafts += [(screen.id, d, "heuristic") for d in heuristics.cases_for_screen(screen, start_id)]

    repairs: list[str] = []
    cases, rejected = accept_drafts(drafts, screens, repairs=repairs)
    warnings += [f"Rejected: {r}" for r in rejected] + [f"Repaired: {r}" for r in repairs]
    if stats is not None:
        proposed = Counter(source for _, _, source in drafts)
        accepted = Counter(c.source for c in cases)
        stats.update({
            "proposed": dict(proposed), "accepted": dict(accepted), "rejected": len(rejected),
            "repaired_steps": len(repairs),
            "valid_pct": {src: round(100 * accepted.get(src, 0) / n, 1) for src, n in proposed.items() if n},
            "fallback_screens": [w.split(":")[0] for w in warnings if "Gemini failed" in w],
            "gemini": {k: v for k, v in designer.stats.items()} if designer else None,
        })
    return screens, cases, warnings
