"""Summary metrics and a self-contained HTML report.

Honesty rules: blocked and skipped cases never count as passed; the pass rate is computed over verified
cases (passed + failed + error) and is always shown next to the blocked count and the overall rate.
"""

from __future__ import annotations

import base64
import html
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import NEGATIVE_CATEGORIES, POSITIVE_CATEGORIES, ReviewStatus, Screen, TestCase, TestResult
from .quality import LEVEL_LABELS, LEVELS, verification_level

# Official Mage Data logo, embedded so the standalone report file shows it without a network fetch.
_LOGO_FILE = Path(__file__).parent / "assets" / "mage-data-logo.svg"
_LOGO = (f'<div class=plate><img alt="Mage Data" src="data:image/svg+xml;base64,'
         f'{base64.b64encode(_LOGO_FILE.read_bytes()).decode()}"></div>') if _LOGO_FILE.exists() else ""

OUTCOMES = ("passed", "failed", "error", "blocked", "skipped")


def _bucket(rows: list[tuple[TestCase, TestResult]]) -> dict[str, int]:
    out = {k: 0 for k in OUTCOMES}
    for _, r in rows:
        out[r.outcome] += 1
    out["tests"] = len(rows)
    out["mandatory"] = sum(c.priority == "P" for c, _ in rows)
    return out


def summarize(screens: list[Screen], cases: list[TestCase], results: list[TestResult], *,
              all_cases: list[TestCase] | None = None, generation_stats: dict | None = None,
              duration_s: float = 0.0, write_scope: list[str] | None = None, write_mode: str = "",
              history: list[dict] | None = None) -> dict[str, Any]:
    by_case = {r.test_case_id: r for r in results}
    executed = [(c, by_case[c.id]) for c in cases if c.id in by_case]
    counts = {k: sum(1 for _, r in executed if r.outcome == k) for k in OUTCOMES}
    verified = counts["passed"] + counts["failed"] + counts["error"]
    flaky = [r.test_case_id for _, r in executed if r.flaky]
    mandatory = [(c, r) for c, r in executed if c.priority == "P"]
    gen = generation_stats or {}
    all_cases = all_cases or cases

    coverage = []
    for s in screens:
        b = _bucket([(c, r) for c, r in executed if c.screen_id == s.id])
        coverage.append({"screen_id": s.id, "screen": s.name or s.path, "path": s.path, "kind": s.kind,
                         "error": s.error, **b, "failed": b["failed"] + b["error"]})
    functional: dict[str, dict] = {}
    for name in sorted({c.functionality or "Other" for c, _ in executed}):
        b = _bucket([(c, r) for c, r in executed if (c.functionality or "Other") == name])
        functional[name] = {**b, "failed": b["failed"] + b["error"]}
    categories = Counter(c.category for c, _ in executed)
    failures = [
        {"test_case_id": c.id, "title": c.title, "screen_id": c.screen_id, "priority": c.priority,
         "functionality": c.functionality, "reason": r.message, "kind": r.failure_kind,
         "screenshot": r.screenshot, "trace": r.trace, "page_errors": r.page_errors}
        for c, r in executed if r.outcome in ("failed", "error")
    ]
    blocked = [{"test_case_id": c.id, "title": c.title, "priority": c.priority, "reason": r.message,
                "kind": r.failure_kind} for c, r in executed if r.outcome == "blocked"]
    log_totals: Counter = Counter()
    for _, r in executed:
        log_totals.update(r.log_summary)

    outcomes_now = {c.id: r.outcome for c, r in executed}
    runs = [*(history or []), {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               **{k: counts[k] for k in OUTCOMES}, "outcomes": outcomes_now}][-10:]
    common = set(outcomes_now)
    for h in runs:
        common &= set(h.get("outcomes", {}))
    consistent = sum(1 for cid in common if len({h["outcomes"][cid] for h in runs}) == 1)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "test environment (own autotest-… records only)" if write_mode == "test_env" else
        "approved writes" if write_scope else "read-only", "write_scope": write_scope or [],
        "generated_cases": len(all_cases),
        "approved_cases": sum(c.status == ReviewStatus.APPROVED for c in all_cases),
        "rejected_in_review": sum(c.status == ReviewStatus.REJECTED for c in all_cases),
        "total": len(executed), **counts, "verified": verified,
        "pass_rate": round(100 * counts["passed"] / verified, 1) if verified else 0.0,
        "pass_rate_all": round(100 * counts["passed"] / len(executed), 1) if executed else 0.0,
        "mandatory_total": len(mandatory),
        "mandatory_passed": sum(r.outcome == "passed" for _, r in mandatory),
        "mandatory_failed": sum(r.outcome in ("failed", "error") for _, r in mandatory),
        "mandatory_blocked": sum(r.outcome == "blocked" for _, r in mandatory),
        "flaky": len(flaky), "flaky_cases": flaky,
        "retried": sum(1 for _, r in executed if r.attempts > 1),
        "stable_pass_rate": round(100 * (counts["passed"] - len(flaky)) / verified, 1) if verified else 0.0,
        "unverified_actions": {
            "blocked_writes": sum(1 for b in blocked if "server write" in b["reason"] or "write mode" in b["reason"]),
            "rejected_at_generation": gen.get("unverified_rejected", 0),
        },
        "duplicates": {"removed": gen.get("duplicates_removed", 0), "by_source": gen.get("duplicates_by_source", {}),
                       "examples": (gen.get("duplicates") or [])[:30]},
        "duration_s": duration_s or round(sum(r.duration_s for _, r in executed), 1),
        "screens_discovered": len(screens),
        "screens_covered": sum(1 for c in coverage if c["tests"]),
        "coverage": coverage, "functional_coverage": functional,
        "scenario_distribution": dict(categories),
        # What passing tests prove (presence < state < interaction < navigation < outcome); computed for old cases too.
        "verification_levels": {
            level: {"tests": sum(1 for c, _ in executed if (c.verification_level or verification_level(c, screens)) == level),
                    "passed": sum(1 for c, r in executed if r.outcome == "passed"
                                  and (c.verification_level or verification_level(c, screens)) == level)}
            for level in LEVELS},
        "positive_negative": {"positive": sum(n for k, n in categories.items() if k in POSITIVE_CATEGORIES),
                              "negative": sum(n for k, n in categories.items() if k in NEGATIVE_CATEGORIES)},
        "failures": failures, "failure_kinds": dict(Counter(f["kind"] or "error" for f in failures)),
        "blocked_cases": blocked, "log_totals": dict(log_totals),
        "execution_history": runs,
        "stability": {"executions": len(runs), "cases_compared": len(common),
                      # One execution cannot show consistency: report it as unknown, not 100%.
                      "consistent_pct": round(100 * consistent / len(common), 1) if common and len(runs) > 1 else None},
    }


def _e(v: Any) -> str:
    return html.escape(str(v if v is not None else ""))


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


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
        if r.trace:
            evidence += f'<div><a href="{_e(r.trace)}">trace.zip</a> <span class=muted>(npx playwright show-trace)</span></div>'
        if getattr(r, "dom", None):
            evidence += f'<div><a href="{_e(r.dom)}">DOM at failure</a></div>'
        logs = "<br>".join(_e(f"[{e['category']}] {e['message']}" + (f" x{e['count']}" if e['count'] > 1 else ""))
                           for e in r.log_events[:10])
        attempts = f"{r.attempts}" + (" <b class=flaky>flaky</b>" if r.flaky else "")
        script = f"<code>test_{c.id.replace('-', '_')}</code>" + (f"<div class=muted>line {r.script_line}</div>"
                                                                   if r.script_line else "")
        level = c.verification_level or verification_level(c, screens)
        details = (f"<div class=muted>Objective: {_e(c.objective)}</div>" if c.objective else "") + \
                  f"<div class=muted>Proves: <b>{_e(level)}</b>" + \
                  (f" &middot; severity {_e(c.severity)}" if c.severity else "") + "</div>" + \
                  "".join(f"<div class=muted>Verifies: {_e(v)}</div>" for v in c.verifies) + \
                  (f"<div class=muted>Pre: {_e('; '.join(c.preconditions))}</div>" if c.preconditions else "") + \
                  (f"<div class=muted>Evidence: {_e(c.evidence)}</div>" if c.evidence else "") + \
                  (f"<div class=muted>Data: {_e(', '.join(c.test_data))}</div>" if c.test_data else "")
        rows.append(
            f'<tr class="{r.outcome}"><td>{c.id}</td><td>{_e(c.screen_id)} {_e(names.get(c.screen_id))}</td>'
            f"<td>{_e(c.functionality)}</td><td>{_e(c.title)}<div class=muted>Expected: {_e(c.expected_result)}</div>"
            f"{details}</td><td>{_e(c.category)}</td><td>{_e(c.priority or '-')}</td>"
            f"<td><b>{r.outcome}</b><div class=muted>{_e(r.failure_kind)} {_e(r.message)}</div></td>"
            f"<td>{r.duration_s}s</td><td>{attempts}</td><td>{script}</td><td>{evidence}</td><td class=logs>{logs}</td></tr>"
        )
    cov = _table(["ID", "Screen", "Kind", "Path", "Tests", "P", "Passed", "Failed", "Blocked", "Skipped", "Notes"], [
        [x["screen_id"], _e(x["screen"]), x["kind"], _e(x["path"]), x["tests"], x["mandatory"], x["passed"],
         x["failed"], x["blocked"], x["skipped"], _e(x["error"] or ("not covered" if not x["tests"] else ""))]
        for x in summary["coverage"]])
    func = _table(["Functionality", "Tests", "P", "Passed", "Failed", "Blocked", "Skipped"], [
        [_e(k), v["tests"], v["mandatory"], v["passed"], v["failed"], v["blocked"], v["skipped"]]
        for k, v in summary["functional_coverage"].items()])
    levels = _table(["A pass proves", "Executed", "Passed"], [
        [_e(LEVEL_LABELS[k]), v["tests"], v["passed"]] for k, v in summary.get("verification_levels", {}).items()
        if v["tests"]])
    dist = _table(["Scenario type", "Cases"], [[_e(k), v] for k, v in sorted(summary["scenario_distribution"].items())])
    fails = _table(["Case", "P", "Kind", "Reason"], [
        [f["test_case_id"], f["priority"] or "-", _e(f["kind"]), _e(f["reason"])] for f in summary["failures"]])
    blocked = _table(["Case", "P", "Why it could not be verified"], [
        [b["test_case_id"], b["priority"] or "-", _e(b["reason"])] for b in summary["blocked_cases"]])
    dups = _table(["Screen", "Rejected duplicate", "Duplicate of", "Why"], [
        [_e(d["screen_id"]), _e(d["title"]), _e(d["duplicate_of"]), _e(d["reason"])]
        for d in summary["duplicates"]["examples"]])
    logs = _table(["Log category", "Events"], [[_e(k), v] for k, v in sorted(summary["log_totals"].items())])
    hist = _table(["Execution", "Passed", "Failed", "Error", "Blocked", "Skipped"], [
        [_e(h["at"]), h["passed"], h["failed"], h["error"], h["blocked"], h["skipped"]]
        for h in summary["execution_history"]])
    env = summary.get("environment") or {}
    vp = env.get("viewport") or {}
    env_line = (f"<p class=muted>Browser: {_e(env.get('browser', 'chromium'))} {_e(env.get('version', '?'))}"
                f" &middot; viewport {_e(vp.get('width', '?'))}x{_e(vp.get('height', '?'))} &middot; locale {_e(env.get('locale', '?'))}"
                f" &middot; timezone {_e(env.get('timezone_id', '?'))} &middot; per-test limit {_e(env.get('test_timeout_s', '?'))}s"
                f" &middot; browser launches {_e(env.get('browser_launches', '?'))}</p>") if env else ""
    card = lambda label, value: f"<div class=card><div class=v>{value}</div><div>{label}</div></div>"  # noqa: E731
    st = summary["stability"]
    uv = summary["unverified_actions"]
    path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>AutoTest report - run {run['id']}</title>
<style>body{{font-family:Inter,system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;margin:0;padding:0 32px 32px;color:#111a33;background:#f4f5f7}}
header.brand{{position:relative;margin:0 -32px 24px;padding:22px 32px;background:linear-gradient(135deg,#0c1630,#122045 45%,#1a3060);color:#fff}}
header.brand .eyebrow{{font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#f09050}}
header.brand h1{{margin:6px 0 0;font-size:24px}}header.brand p{{color:#b7c0d4;margin:8px 0 0}}header.brand b{{color:#fff}}
.plate{{position:absolute;right:32px;top:20px;background:#fff;border-radius:8px;padding:8px 12px}}.plate img{{width:auto;height:26px;border:0;display:block}}
h2{{color:#122045;font-size:17px;margin-top:28px}}table{{border-collapse:collapse;width:100%;margin:12px 0 28px;background:#fff}}
td,th{{border:1px solid #e3e6ec;padding:6px;font-size:13px;vertical-align:top;text-align:left}}th{{background:#eef0f4;color:#122045}}
.cards{{display:flex;gap:12px;flex-wrap:wrap}}.card{{background:#fff;border:1px solid #e3e6ec;border-top:3px solid #e67425;border-radius:8px;padding:12px 18px;min-width:110px}}
.v{{font-size:26px;font-weight:700;color:#122045}}.muted{{color:#6b7690;font-size:12px}}img{{width:160px;border:1px solid #e3e6ec}}
a{{color:#b4511a}}tr.failed td,tr.error td{{background:#fff5f5}}tr.skipped td{{background:#fffbea}}tr.blocked td{{background:#eef2fb}}
.flaky{{color:#b45309}}.logs{{font-family:monospace;font-size:11px;max-width:340px}}.grid{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}</style>
</head><body><header class=brand>{_LOGO}<div class=eyebrow>Mage Data &middot; AutoTest</div><h1>AutoTest report - run #{run['id']}</h1>
<p>Target: <b>{_e(run['url'])}</b> &middot; generated {summary['generated_at']} &middot; AI mode: {_e(run['ai_mode'])}
&middot; execution mode: <b>{_e(summary['mode'])}</b>{(' (' + _e(', '.join(summary['write_scope'])) + ')') if summary['write_scope'] else ''}
&middot; duration {summary['duration_s']}s</p></header>{env_line}
<div class=cards>{card('Generated', summary['generated_cases'])}{card('Executed', summary['total'])}{card('Passed', summary['passed'])}
{card('Failed', summary['failed'] + summary['error'])}{card('Blocked', summary['blocked'])}{card('Skipped', summary['skipped'])}
{card('Flaky', summary['flaky'])}{card('Pass rate (all executed)', str(summary['pass_rate_all']) + '%')}{card('Pass rate (excluding ' + str(summary['blocked']) + ' blocked)', str(summary['pass_rate']) + '%')}
{card('Priority (P) cases', f"{summary['mandatory_passed']}/{summary['mandatory_total']} passed")}{card('Mandatory failed', summary['mandatory_failed'])}
{card('Mandatory blocked', summary['mandatory_blocked'])}{card('Screens covered', f"{summary['screens_covered']}/{summary['screens_discovered']}")}
{card('Duplicates removed', summary['duplicates']['removed'])}{card('Unverified actions', uv['blocked_writes'] + uv['rejected_at_generation'])}
{card('Consistency', (str(st['consistent_pct']) + '% same outcome over ' + str(st['executions']) + ' executions') if st['consistent_pct'] is not None else 'n/a (needs 2 executions)')}</div>
<p class=muted>Pass rate (all executed) = passed / executed. Pass rate (excluding blocked) = passed / (passed + failed + error). Blocked cases could not be verified (read-only mode blocked a
server write, the action was outside the approved write scope, or the site showed a bot challenge) and never count as passed.
Unverified actions = {uv['blocked_writes']} cases blocked at execution + {uv['rejected_at_generation']} proposals rejected at generation
because they never checked their outcome.</p>
<div class=grid><div><h2>Functional coverage</h2>{func}</div><div><h2>Scenario distribution</h2>
<p>Positive-type: {summary['positive_negative']['positive']} &middot; negative-type: {summary['positive_negative']['negative']}</p>{dist}</div></div>
<h2>What the passing tests prove</h2><p class=muted>A pass proves only what its checks observe. Presence-only
passes show a page or element is there; they do not show that a feature works.</p>{levels}
<h2>Screen coverage</h2>{cov}
<h2>Failures</h2>{fails if summary['failures'] else '<p>None.</p>'}
<h2>Blocked (not verified)</h2>{blocked if summary['blocked_cases'] else '<p>None.</p>'}
<h2>Results and traceability (screen &rarr; test case &rarr; script &rarr; execution &rarr; screenshot &rarr; logs &rarr; result)</h2>
<table><tr><th>Case</th><th>Screen</th><th>Function</th><th>Scenario / expected</th><th>Type</th><th>P</th><th>Result</th><th>Time</th><th>Attempts</th><th>Script</th><th>Screenshot</th><th>Classified logs</th></tr>
{''.join(rows)}</table>
<div class=grid><div><h2>Log events by category</h2>{logs}<p class=muted>blocked = requests AutoTest's safety guard aborted and their
side effects (not site defects); third_party = analytics/off-site resources; application = the site's own errors.</p></div>
<div><h2>Execution history</h2>{hist}</div></div>
<h2>Duplicate detection</h2><p>{summary['duplicates']['removed']} proposals removed as duplicates of accepted cases (by title, or by
the same actions, data and checks on a shared element).</p>{dups if summary['duplicates']['examples'] else ''}
<p class=muted>Transient failures (timeouts, network, browser crashes) are retried once; a test that then passes is counted as passed
and listed as <b>flaky</b>. Assertion failures are not retried. Destructive controls (delete, pay, checkout, log out) are never
clicked; payment providers and checkout/payment/delete/logout paths are always blocked.</p>
</body></html>""")
