"""Summary metrics and a self-contained HTML report."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Screen, TestCase, TestResult


def summarize(screens: list[Screen], cases: list[TestCase], results: list[TestResult]) -> dict[str, Any]:
    by_case = {r.test_case_id: r for r in results}
    executed = [c for c in cases if c.id in by_case]
    counts = {k: sum(1 for r in results if r.outcome == k) for k in ("passed", "failed", "skipped", "error")}
    ran = counts["passed"] + counts["failed"] + counts["error"]
    coverage = []
    for s in screens:
        sc = [c for c in executed if c.screen_id == s.id]
        rs = [by_case[c.id] for c in sc]
        coverage.append({
            "screen_id": s.id, "screen": s.name or s.path, "path": s.path, "error": s.error,
            "tests": len(sc), "mandatory": sum(c.priority == "P" for c in sc),
            "passed": sum(r.outcome == "passed" for r in rs), "failed": sum(r.outcome in ("failed", "error") for r in rs),
            "skipped": sum(r.outcome == "skipped" for r in rs),
        })
    failures = [
        {"test_case_id": c.id, "title": c.title, "screen_id": c.screen_id, "priority": c.priority,
         "reason": by_case[c.id].message, "screenshot": by_case[c.id].screenshot, "trace": by_case[c.id].trace,
         "page_errors": by_case[c.id].page_errors}
        for c in executed if by_case[c.id].outcome in ("failed", "error")
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": len(executed), **counts,
        "pass_rate": round(100 * counts["passed"] / ran, 1) if ran else 0.0,
        "mandatory_failed": sum(1 for f in failures if f["priority"] == "P"),
        "flaky": sum(1 for r in results if r.flaky),
        "flaky_cases": [r.test_case_id for r in results if r.flaky],
        "retried": sum(1 for r in results if r.attempts > 1),
        "stable_pass_rate": round(100 * (counts["passed"] - sum(1 for r in results if r.flaky)) / ran, 1) if ran else 0.0,
        "screens_discovered": len(screens),
        "screens_covered": sum(1 for c in coverage if c["tests"]),
        "coverage": coverage, "failures": failures,
    }


def _e(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def write_html(path: Path, run: dict[str, Any], summary: dict[str, Any], screens: list[Screen],
               cases: list[TestCase], results: list[TestResult]) -> None:
    by_case = {r.test_case_id: r for r in results}
    names = {s.id: s.name or s.path for s in screens}
    rows = []
    for c in cases:
        r = by_case.get(c.id)
        if not r:
            continue
        evidence = (f'<a href="{_e(r.screenshot)}"><img src="{_e(r.screenshot)}" alt="screenshot {c.id}"></a>'
                    if r.screenshot else "")
        logs = "<br>".join(_e(x) for x in (r.page_errors + r.console)[:12])
        if r.trace:
            evidence += f'<div><a href="{_e(r.trace)}">trace.zip</a> <span class=muted>(npx playwright show-trace)</span></div>'
        attempts = f"{r.attempts}" + (" <b class=flaky>flaky</b>" if r.flaky else "")
        rows.append(
            f'<tr class="{r.outcome}"><td>{c.id}</td><td>{_e(c.screen_id)} {_e(names.get(c.screen_id))}</td>'
            f"<td>{_e(c.title)}<div class=muted>{_e(c.expected_result)}</div></td><td>{_e(c.category)}</td>"
            f"<td>{_e(c.priority or '-')}</td><td><b>{r.outcome}</b><div class=muted>{_e(r.message)}</div></td>"
            f"<td>{r.duration_s}s</td><td>{attempts}</td><td><code>test_{c.id.replace('-', '_')}</code></td>"
            f"<td>{evidence}</td><td class=logs>{logs}</td></tr>"
        )
    cov = "".join(
        f"<tr><td>{x['screen_id']}</td><td>{_e(x['screen'])}</td><td>{_e(x['path'])}</td><td>{x['tests']}</td>"
        f"<td>{x['mandatory']}</td><td>{x['passed']}</td><td>{x['failed']}</td><td>{x['skipped']}</td>"
        f"<td>{_e(x['error'] or ('not covered' if not x['tests'] else ''))}</td></tr>"
        for x in summary["coverage"]
    )
    card = lambda label, value: f"<div class=card><div class=v>{value}</div><div>{label}</div></div>"  # noqa: E731
    path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>AutoTest report - run {run['id']}</title>
<style>body{{font-family:system-ui,sans-serif;margin:24px;color:#1f2933}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px}}
td,th{{border:1px solid #e4e7eb;padding:6px;font-size:13px;vertical-align:top;text-align:left}}th{{background:#f5f7fa}}
.cards{{display:flex;gap:12px;flex-wrap:wrap}}.card{{border:1px solid #e4e7eb;border-radius:8px;padding:12px 18px;min-width:110px}}
.v{{font-size:26px;font-weight:700}}.muted{{color:#7b8794;font-size:12px}}img{{width:160px;border:1px solid #ddd}}
tr.failed td,tr.error td{{background:#fff5f5}}tr.skipped td{{background:#fffbea}}.flaky{{color:#b45309}}.logs{{font-family:monospace;font-size:11px;max-width:320px}}</style>
</head><body><h1>AutoTest report - run #{run['id']}</h1>
<p>Target: <b>{_e(run['url'])}</b> &middot; generated {summary['generated_at']} &middot; AI mode: {_e(run['ai_mode'])}</p>
<div class=cards>{card('Total', summary['total'])}{card('Passed', summary['passed'])}{card('Failed', summary['failed'] + summary['error'])}
{card('Skipped', summary['skipped'])}{card('Flaky', summary['flaky'])}{card('Pass rate', str(summary['pass_rate']) + '%')}{card('Mandatory failed', summary['mandatory_failed'])}
{card('Screens covered', f"{summary['screens_covered']}/{summary['screens_discovered']}")}</div>
<h2>Screen coverage</h2><table><tr><th>ID</th><th>Screen</th><th>Path</th><th>Tests</th><th>P</th><th>Passed</th><th>Failed</th><th>Skipped</th><th>Notes</th></tr>{cov}</table>
<h2>Results and traceability (screen &rarr; test case &rarr; script &rarr; result)</h2>
<table><tr><th>Case</th><th>Screen</th><th>Scenario / expected</th><th>Type</th><th>Priority</th><th>Result</th><th>Time</th><th>Attempts</th><th>Script</th><th>Screenshot</th><th>Logs</th></tr>
{''.join(rows)}</table>
<p class=muted>Transient failures (timeouts, network, browser crashes) are retried once; a test that then passes is
counted as passed and listed as <b>flaky</b>. Assertion failures are not retried.</p>
<p class=muted>Read-only execution: non-GET requests, off-site navigation and payment providers are blocked. Destructive controls are never clicked.</p>
</body></html>""")
