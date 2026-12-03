"""Run the generated pytest suite in a subprocess and collect results + evidence."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .models import TestCase, TestResult
from .safety import redact

# Only these variables reach the test process; AI keys and other secrets never do.
_NEVER_PASS = {"AUTOTEST_SESSION_KEY"}  # the vault key stays in the backend
_PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH", "SYSTEMROOT")


def _child_env(artifacts: Path, action_timeout_ms: int, nav_timeout_ms: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _PASSTHROUGH}
    # test credentials/data are supplied by the operator as AUTOTEST_* variables
    env.update({k: v for k, v in os.environ.items()
                if k.startswith("AUTOTEST_") and k not in _NEVER_PASS})
    env.update({
        "AUTOTEST_ARTIFACTS": str(artifacts),
        "AUTOTEST_ACTION_TIMEOUT_MS": str(action_timeout_ms),
        "AUTOTEST_NAV_TIMEOUT_MS": str(nav_timeout_ms),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


def _first_line(text: str | None, limit: int = 400) -> str:
    text = (text or "").strip()
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("E ") or "Error" in line or "assert" in line.lower():
            return line.removeprefix("E").strip()[:limit]
    return text.splitlines()[0][:limit] if text else ""


def parse_junit(path: Path) -> dict[str, tuple[str, float, str]]:
    """Map test function name -> (outcome, seconds, message)."""
    results: dict[str, tuple[str, float, str]] = {}
    if not path.exists():
        return results
    for tc in ET.parse(path).getroot().iter("testcase"):
        name, seconds = tc.get("name", ""), float(tc.get("time", "0") or 0)
        outcome, message = "passed", ""
        for tag, kind in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            node = tc.find(tag)
            if node is not None:
                outcome = kind
                message = _first_line(node.get("message")) or _first_line(node.text)
                break
        results[name] = (outcome, seconds, message)
    return results


TRANSIENT_PATTERNS = re.compile(
    r"(?i)(timeout|timed out|net::err|target (page, context or browser )?(has been )?closed|crash|"
    r"econn(reset|refused)|navigation failed|returned http 5\d\d|browser has disconnected)"
)


def is_transient(message: str) -> bool:
    """Retry only failures that can plausibly be timing/network/browser noise."""
    return bool(TRANSIENT_PATTERNS.search(message or ""))


def _run_pytest(suite_dir: Path, attempt: int, selected: list[str] | None, env: dict[str, str],
                timeout_s: int) -> tuple[dict[str, tuple[str, float, str]], str]:
    junit = suite_dir / f"junit-attempt-{attempt}.xml"
    targets = [f"test_generated.py::{name}" for name in selected] if selected else [str(suite_dir)]
    cmd = [sys.executable, "-m", "pytest", *targets, "-c", str(suite_dir / "pytest.ini"),
           "--rootdir", str(suite_dir), f"--junitxml={junit}", "-q", "-rfEs", "--tb=short"]
    try:
        proc = subprocess.run(cmd, cwd=suite_dir, env=env, capture_output=True, text=True, timeout=timeout_s)
        output = proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as exc:
        output = f"Execution timed out after {timeout_s}s\n{exc.stdout or ''}"
    return parse_junit(junit), output


def _evidence(suite_dir: Path, attempt: int, case_id: str) -> dict:
    folder = suite_dir / "artifacts" / f"attempt-{attempt}"
    log_file = folder / f"{case_id}.json"
    log = json.loads(log_file.read_text()) if log_file.exists() else {}
    rel = lambda p: f"tests/artifacts/attempt-{attempt}/{p.name}" if p.exists() else None  # noqa: E731
    return {"log": log, "screenshot": rel(folder / f"{case_id}.png"), "trace": rel(folder / f"{case_id}.zip")}


def execute(
    suite_dir: Path,
    cases: list[TestCase],
    timeout_s: int = 300,
    action_timeout_ms: int = 5000,
    nav_timeout_ms: int = 15000,
    extra_env: dict[str, str] | None = None,
    max_retries: int | None = None,
) -> tuple[list[TestResult], str]:
    """Run all cases, then re-run only transient failures (default 1 retry, AUTOTEST_RETRIES).

    A case that fails and later passes is reported as passed + flaky. Every attempt keeps its own
    screenshot, log and (for failures) Playwright trace under artifacts/attempt-N/.
    """
    retries = int(os.getenv("AUTOTEST_RETRIES", "1")) if max_retries is None else max_retries
    names = {c.id: "test_" + c.id.replace("-", "_") for c in cases}
    history: dict[str, list[dict]] = {c.id: [] for c in cases}
    outputs: list[str] = []
    selected: list[str] | None = None
    for attempt in range(1, retries + 2):
        artifacts = suite_dir / "artifacts" / f"attempt-{attempt}"
        artifacts.mkdir(parents=True, exist_ok=True)
        env = {**_child_env(artifacts, action_timeout_ms, nav_timeout_ms), **(extra_env or {})}
        parsed, output = _run_pytest(suite_dir, attempt, selected, env, timeout_s)
        outputs.append(f"===== attempt {attempt}" + (f" (retrying {len(selected)} transient failures)"
                                                      if selected else "") + f" =====\n{output}")
        for case in cases:
            if selected is not None and names[case.id] not in selected:
                continue
            outcome, seconds, message = parsed.get(names[case.id], ("error", 0.0, "Test did not run (see pytest output)."))
            history[case.id].append({"attempt": attempt, "outcome": outcome, "duration_s": round(seconds, 2),
                                     "message": message, **_evidence(suite_dir, attempt, case.id)})
        selected = [names[c.id] for c in cases
                    if history[c.id][-1]["outcome"] in ("failed", "error") and is_transient(history[c.id][-1]["message"])]
        if not selected:
            break
    output = "\n".join(outputs)
    (suite_dir / "pytest_output.txt").write_text(output)

    results: list[TestResult] = []
    for case in cases:
        attempts = history[case.id]
        final = attempts[-1]
        log = final.pop("log")
        for a in attempts:
            a.pop("log", None)
        console = log.get("console", []) + [f"[blocked] {b}" for b in log.get("blocked_requests", [])]
        console += [f"[requestfailed] {r}" for r in log.get("failed_requests", [])]
        failed_before = any(a["outcome"] in ("failed", "error") for a in attempts[:-1])
        results.append(TestResult(
            test_case_id=case.id, outcome=final["outcome"], duration_s=round(sum(a["duration_s"] for a in attempts), 2),
            message=final["message"] or (attempts[0]["message"] if failed_before else ""),
            screenshot=final["screenshot"], trace=final["trace"] or next((a["trace"] for a in attempts if a["trace"]), None),
            console=[redact(c) for c in console[:50]], page_errors=[redact(e) for e in log.get("page_errors", [])[:20]],
            attempts=len(attempts), flaky=final["outcome"] == "passed" and failed_before, history=attempts,
        ))
    return results, output
