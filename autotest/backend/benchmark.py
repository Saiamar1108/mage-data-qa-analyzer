"""End-to-end benchmark against the DemoShop fixture (known ground truth).

    .venv/bin/python benchmark.py --mode gemini --repeats 3

Measures screen discovery, generated-case validity, locator accuracy, execution reliability,
Gemini fallbacks and token usage. Writes JSON + Markdown to autotest/benchmark/.
The login is scripted here because DemoShop's credentials are public fixture data; real sites use the
manual login browser instead.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
OUT_DIR = BACKEND.parent / "benchmark"
DEMO = BACKEND / "demo_site"
LOCATOR_FAILURE = re.compile(r"(?i)(strict mode violation|waiting for (get_by|locator)|element is not (visible|attached)"
                             r"|resolved to \d+ elements)")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve_demo() -> tuple[subprocess.Popen, str]:
    port = _free_port()
    # demo_server.py serves demo_site/ plus the stateful cart, search and 404 handling.
    proc = subprocess.Popen([sys.executable, str(BACKEND / "demo_server.py"), str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, f"http://127.0.0.1:{port}"


def _scripted_login(origin: str) -> dict:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        page.goto(origin + "/login.html")
        page.fill("#username", "demo")
        page.fill("#password", "demo123")
        page.get_by_role("button", name="Sign in", exact=True).click()
        page.fill("#otp", "246810")
        page.get_by_role("button", name="Verify").click()
        page.wait_for_url("**/members.html")
        state = context.storage_state()
        browser.close()
        return state


def _reason_bucket(message: str) -> str:
    m = message.lower()
    for key, bucket in [("unknown element", "unknown element id"), ("unknown screen", "unknown screen id"),
                        ("destructive", "destructive click"), ("secret_env", "credential handling"),
                        ("never seen", "unseen text assumption"), ("never observed", "unobserved navigation"),
                        ("business-rule", "unsupported validity assumption"), ("maxlength", "maxlength assumption"),
                        ("duplicate", "duplicate"), ("not on the current screen", "element on wrong screen"),
                        ("not explored", "unexplored screen"), ("cannot be", "action/element mismatch")]:
        if key in m:
            return bucket
    return "other"


def _verify_locators(screens, origin: str, cases) -> dict:
    """Re-open every screen in a fresh browser and check each locator still resolves to exactly 1 element."""
    from playwright.sync_api import sync_playwright

    from app import locators

    elements = {e.id: e for s in screens for e in s.elements}
    used = {st.element_id for c in cases for st in c.steps if st.element_id}
    ok, total, bad = 0, 0, []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(storage_state=os.environ.get("_BENCH_STATE"))
        page = context.new_page()
        page.on("dialog", lambda d: d.dismiss())
        for s in screens:
            if s.error or not s.elements:
                continue
            try:
                page.goto("about:blank")
                page.goto(origin + s.path, wait_until="domcontentloaded")
                for eid in s.entry:
                    locators.resolve(page, elements[eid].locator).click(timeout=3000)
                    page.wait_for_timeout(300)
            except Exception:
                bad += [e.id for e in s.elements]
                total += len(s.elements)
                continue
            for e in s.elements:
                total += 1
                try:
                    if locators.resolve(page, e.locator).count() == 1:
                        ok += 1
                        continue
                except Exception:
                    pass
                bad.append(e.id)
        browser.close()
    used_bad = [b for b in bad if b in used]
    return {"elements_checked": total, "unique_on_reload": ok,
            "accuracy_pct": round(100 * ok / total, 1) if total else 0.0,
            "used_in_cases": len(used), "used_unresolved": used_bad, "unresolved": bad[:30]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["gemini", "heuristic"], default="gemini")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-screens", type=int, default=25)
    args = ap.parse_args()

    data_dir = Path(tempfile.mkdtemp(prefix="autotest-bench-"))
    os.environ["AUTOTEST_DATA_DIR"] = str(data_dir)
    os.environ["AUTOTEST_MAX_SCREENS"] = str(args.max_screens)
    os.environ.setdefault("AUTOTEST_PASSWORD", "demo123")  # fixture credential for generated login tests
    sys.path.insert(0, str(BACKEND))
    from app.config import get_settings
    from app.db import Store
    from app.explorer import screen_key
    from app.models import ReviewStatus
    from app.pipeline import Pipeline
    from app.sessions import SessionManager, SessionVault

    truth = json.loads((DEMO / "ground_truth.json").read_text())
    server, origin = _serve_demo()
    started = time.monotonic()
    try:
        settings = get_settings()
        store = Store(settings.data_dir / "autotest.sqlite3")
        sessions = SessionManager(settings.data_dir / "autotest.sqlite3", SessionVault(settings.data_dir / "sessions"))
        state = _scripted_login(origin)
        session = sessions.import_state("DemoShop member", origin + "/login.html", state)
        pipeline = Pipeline(settings, store, sessions)

        t0 = time.monotonic()
        run_id = pipeline.start(origin + "/index.html", False, args.mode, args.max_screens, background=False,
                                session_id=session["id"])
        discovery_s = round(time.monotonic() - t0, 1)
        run = store.get_run(run_id)
        if run["stage"] != "awaiting_review":
            raise SystemExit(f"Run failed during discovery: {run['error']}")
        screens, cases = store.get_screens(run_id), store.get_test_cases(run_id)
        summary = run["summary"] or {}

        # ---- discovery metrics
        found_keys = {screen_key(s.url) for s in screens if s.kind == "page"}
        expected = set(truth["public_pages"]) | set(truth["auth_pages"])
        found_states = {s.trigger_label for s in screens if s.kind == "state"}
        discovery = {
            "screens": len(screens), "pages": sum(s.kind == "page" for s in screens),
            "states": sum(s.kind == "state" for s in screens),
            "page_recall_pct": round(100 * len(found_keys & expected) / len(expected), 1),
            "auth_page_recall_pct": round(100 * len(found_keys & set(truth["auth_pages"])) / len(truth["auth_pages"]), 1),
            "state_recall_pct": round(100 * len(found_states & set(truth["states"])) / len(truth["states"]), 1),
            "missed_pages": sorted(expected - found_keys), "missed_states": sorted(set(truth["states"]) - found_states),
            "unexpected_pages": sorted(found_keys - expected),
            "unexpected_states": sorted(found_states - set(truth["states"])),
            "duplicate_fingerprints": len(screens) - len({s.fingerprint or s.id for s in screens}),
            "safety_violations": sorted((found_states & set(truth["never_clicked"]))
                                        | {s.path for s in screens if s.path in truth["never_visited"]}),
            "exploration_warnings": summary.get("exploration_warnings", []),
            "seconds": discovery_s,
        }

        # ---- generation metrics
        stats = summary.get("generation_stats", {})
        rejected = [w for w in summary.get("generation_warnings", []) if w.startswith("Rejected:")]
        by_source = Counter(re.search(r"/(\w+)\]", w).group(1) for w in rejected if re.search(r"/(\w+)\]", w))
        reasons = Counter(_reason_bucket(w) for w in rejected if "/gemini]" in w)
        generation = {
            "cases_accepted": len(cases), "by_source": dict(Counter(c.source for c in cases)),
            "proposed": stats.get("proposed"), "valid_pct": stats.get("valid_pct"),
            "rejected_by_source": dict(by_source), "gemini_rejection_reasons": dict(reasons),
            "priority_P": sum(c.priority == "P" for c in cases), "priority_blank": sum(c.priority == "" for c in cases),
            "categories": dict(Counter(c.category for c in cases)),
            "fallback_screens": stats.get("fallback_screens", []),
            "fallback_reasons": [w for w in summary.get("generation_warnings", []) if "Gemini failed" in w],
            "gemini_usage": stats.get("gemini"),
            "rejected_examples": rejected[:15],
            "repaired_steps": stats.get("repaired_steps", 0),
            "repaired_examples": [w for w in summary.get("generation_warnings", []) if w.startswith("Repaired:")][:15],
        }

        # ---- locator accuracy (fresh browser, same session)
        with sessions.vault.temp_file(session["id"], data_dir / "tmp") as state_file:
            os.environ["_BENCH_STATE"] = str(state_file)
            locator = _verify_locators(screens, origin, cases)
            os.environ.pop("_BENCH_STATE", None)

        # ---- execution reliability (approve everything, run N times)
        for c in cases:
            c.status = ReviewStatus.APPROVED
            store.upsert_test_case(run_id, c)
        runs = []
        for i in range(args.repeats):
            t0 = time.monotonic()
            pipeline.execute(run_id, background=False)
            results = store.get_results(run_id)
            run = store.get_run(run_id)
            if run["stage"] != "completed":
                raise SystemExit(f"Execution {i + 1} failed: {run['error']}")
            runs.append({"seconds": round(time.monotonic() - t0, 1),
                         "outcomes": {r.test_case_id: r.outcome for r in results},
                         "flaky": [r.test_case_id for r in results if r.flaky],
                         "locator_failures": [r.test_case_id for r in results if LOCATOR_FAILURE.search(r.message)],
                         "messages": {r.test_case_id: r.message for r in results if r.outcome != "passed"},
                         "summary": {k: run["summary"][k] for k in ("total", "passed", "failed", "skipped", "error",
                                                                     "pass_rate", "flaky", "stable_pass_rate")}})
        screen_of = {c.id: c.screen_id for c in cases}
        path_of = {s.id: s.path for s in screens}
        defect_ids = {s.id for s in screens if s.path in truth["defect_paths"]}
        consistent = sum(1 for c in cases if len({r["outcomes"][c.id] for r in runs}) == 1)
        last = runs[-1]["outcomes"]
        failing = {cid for cid, o in last.items() if o in ("failed", "error")}
        false_failures = sorted(cid for cid in failing if screen_of[cid] not in defect_ids)
        execution = {
            "repeats": args.repeats, "per_run": [r["summary"] | {"seconds": r["seconds"]} for r in runs],
            "outcome_consistency_pct": round(100 * consistent / len(cases), 1) if cases else 0.0,
            "flaky_cases_any_run": sorted({f for r in runs for f in r["flaky"]}),
            "locator_failures_any_run": sorted({f for r in runs for f in r["locator_failures"]}),
            "defects_detected": sorted({path_of[screen_of[c]] for c in failing if screen_of[c] in defect_ids}),
            "defects_expected": truth["defect_paths"],
            "false_failures": [{"case": cid, "screen": path_of[screen_of[cid]], "title": next(c.title for c in cases if c.id == cid),
                                "message": runs[-1]["messages"].get(cid, "")} for cid in false_failures],
            "skipped": [{"case": cid, "message": runs[-1]["messages"].get(cid, "")} for cid, o in last.items() if o == "skipped"],
        }
    finally:
        server.terminate()

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": args.mode, "model": os.getenv("GEMINI_MODEL", "") if args.mode == "gemini" else None,
        "total_seconds": round(time.monotonic() - started, 1),
        "discovery": discovery, "generation": generation, "locators": locator, "execution": execution,
    }
    OUT_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path = OUT_DIR / f"benchmark-{args.mode}-{stamp}.json"
    json_path.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: report[k] for k in ("mode", "total_seconds")}, indent=2))
    print(f"wrote {json_path}")


if __name__ == "__main__":
    main()
