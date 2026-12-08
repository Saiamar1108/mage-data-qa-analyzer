"""Screen analysis + test-case generation.

Gemini designs cases per screen (structured output). Deterministic rules add a grounded coverage floor
and the cross-screen scenarios (search, state changes) Gemini cannot see from one screen. Everything is
then validated and de-duplicated by intent in steps.accept_drafts.
"""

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
    coverage: str = "standard",
) -> tuple[list[Screen], list[TestCase], list[str]]:
    """Return (screens with names/purposes, accepted test cases, warnings)."""
    report = progress or (lambda _m: None)
    warnings: list[str] = []
    drafts: list[tuple[str, TestCaseDraft, str]] = []
    start_id = screens[0].id if screens else ""

    for screen in screens:
        screen.name = heuristics.screen_name(screen)
    for screen in screens:
        if designer and not screen.error and screen.elements:
            report(f"Gemini analysing {screen.id} {screen.path}")
            try:
                plan = designer.plan_screen(screen, screens)
                screen.name = plan.screen_name.strip()[:60] or screen.name
                screen.purpose = plan.purpose.strip()[:300]
                drafts += [(screen.id, d, "gemini") for d in plan.test_cases]
            except AIError as exc:
                warnings.append(f"{screen.id}: Gemini failed ({exc}); used rule-based cases.")
        report(f"Rule-based cases for {screen.id} {screen.path}")
        if not screen.purpose:
            screen.purpose = "Page could not be loaded." if screen.error else ""
        cap = 200 if coverage == "full" else heuristics.MAX_CASES_PER_SCREEN
        drafts += [(screen.id, d, "heuristic") for d in heuristics.cases_for_screen(screen, start_id, screens, cap)]
    drafts += [(sid, d, "heuristic") for sid, d in heuristics.search_cases(screens, start_id)]
    drafts += [(sid, d, "heuristic") for sid, d in heuristics.filter_cases(screens)]
    drafts += [(sid, d, "heuristic") for sid, d in heuristics.effect_cases(screens)]

    repairs: list[str] = []
    duplicates: list[dict] = []
    cases, rejected = accept_drafts(drafts, screens, repairs=repairs, duplicates=duplicates)
    warnings += [f"Rejected: {r}" for r in rejected if "duplicate of" not in r]
    warnings += [f"Repaired: {r}" for r in repairs]
    if stats is not None:
        proposed = Counter(source for _, _, source in drafts)
        accepted = Counter(c.source for c in cases)
        dup_by_source = Counter(d["source"] for d in duplicates)
        stats.update({
            "proposed": dict(proposed), "accepted": dict(accepted),
            "rejected": len(rejected) - len(duplicates), "duplicates_removed": len(duplicates),
            "duplicates": duplicates[:200], "duplicates_by_source": dict(dup_by_source),
            "repaired_steps": len(repairs),
            # valid % = accepted / (proposed - duplicates): duplicates are valid but redundant
            "valid_pct": {src: round(100 * accepted.get(src, 0) / max(1, n - dup_by_source.get(src, 0)), 1)
                          for src, n in proposed.items() if n},
            "unverified_rejected": sum(1 for r in rejected if "never checks its outcome" in r
                                       or "never verified" in r),
            "fallback_screens": [w.split(":")[0] for w in warnings if "Gemini failed" in w],
            "gemini": {k: v for k, v in designer.stats.items()} if designer else None,
        })
    return screens, cases, warnings
