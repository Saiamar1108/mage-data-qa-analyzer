"""Run the generated pytest suite in a subprocess and collect results + evidence."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from . import logclass, masking, tlspin
from .egress import EgressProxy
from .jobs import JobCancelled
from .models import TestCase, TestResult
from .safety import redact

# Only these variables reach the test process; AI keys and other secrets never do.
_NEVER_PASS = {"AUTOTEST_SESSION_KEY"}  # the vault key stays in the backend
_PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH", "SYSTEMROOT")


def _child_env(artifacts: Path, action_timeout_ms: int, nav_timeout_ms: int,
               write_scope: list[str] | None = None, write_mode: str = "") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _PASSTHROUGH}
    # test credentials/data are supplied by the operator as AUTOTEST_* variables
    env.update({k: v for k, v in os.environ.items()
                if k.startswith("AUTOTEST_") and k not in _NEVER_PASS})
    env.update({
        "AUTOTEST_ARTIFACTS": str(artifacts),
        "AUTOTEST_ACTION_TIMEOUT_MS": str(action_timeout_ms),
        "AUTOTEST_NAV_TIMEOUT_MS": str(nav_timeout_ms),
        "AUTOTEST_WRITE_SCOPE": json.dumps(write_scope or []),
        "AUTOTEST_WRITE_MODE": write_mode if write_mode == "test_env" else "",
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
    """Map test function name -> (outcome, seconds, message). Skips raised by blocked() become 'blocked'."""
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
                if "AUTOTEST_BLOCKED" in (node.get("message") or "") + (node.text or ""):
                    outcome = "blocked"
                    raw = node.get("message") or node.text or ""
                    message = raw[raw.index("AUTOTEST_BLOCKED"):].splitlines()[0][:400]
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


def _kill_group(proc: subprocess.Popen, grace_s: float = 5.0) -> None:
    """Stop pytest *and* everything it started (Chromium and its helpers): they share a process group."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=grace_s)
            return
        except subprocess.TimeoutExpired:
            continue


def parse_results_jsonl(path: Path) -> dict[str, tuple[str, float, str]]:
    """Per-test results the conftest appends as each test finishes; used when pytest was killed before it
    wrote the JUnit file (suite timeout, cancellation)."""
    results: dict[str, tuple[str, float, str]] = {}
    if not path.exists():
        return results
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue  # a line cut off by the kill
        outcome = {"passed": "passed", "failed": "failed" if row["when"] == "call" else "error",
                   "skipped": "skipped"}[row["outcome"]]
        message = row.get("message") or ""
        if "AUTOTEST_BLOCKED" in message:
            outcome = "blocked"
            message = message[message.index("AUTOTEST_BLOCKED"):].splitlines()[0][:400]
        else:
            message = _first_line(message)
        results[row["name"]] = (outcome, float(row.get("seconds") or 0), message)
    return results


def clean_previous_outputs(suite_dir: Path) -> None:
    """Remove results and evidence of an earlier execution of the same suite. Without this, a re-execution
    killed before pytest wrote its JUnit file reported the *previous* execution's outcomes and screenshots."""
    for pattern in ("junit-attempt-*.xml", "results-attempt-*.jsonl", "egress-attempt-*.json", "pytest_output.txt",
                    "environment.json"):
        for old in suite_dir.glob(pattern):
            old.unlink()
    shutil.rmtree(suite_dir / "artifacts", ignore_errors=True)


def _run_pytest(suite_dir: Path, attempt: int, selected: list[str] | None, env: dict[str, str],
                timeout_s: int, cancel: threading.Event | None = None,
                egress_origin: str | None = None, tag: str = "",
                deadline: float | None = None) -> tuple[dict[str, tuple[str, float, str]], str]:
    """Run one pytest process. With `egress_origin`, its browsers connect only through an egress proxy of its own
    for that target; refused connections are written to egress-attempt-N<tag>.json. `tag` names the files of one
    of several processes of the same attempt; `deadline` (monotonic) is the attempt's shared time limit."""
    if not egress_origin:
        return _run_pytest_inner(suite_dir, attempt, selected, env, timeout_s, cancel, tag, deadline)
    proxy = EgressProxy.for_origin(egress_origin)
    try:
        with proxy:
            return _run_pytest_inner(suite_dir, attempt, selected, {**env, "AUTOTEST_PROXY": proxy.url}, timeout_s,
                                     cancel, tag, deadline)
    finally:
        (suite_dir / f"egress-attempt-{attempt}{tag}.json").write_text(json.dumps(
            [{"at": b.at, "host": b.host, "port": b.port, "reason": b.reason} for b in proxy.blocked]))


def _run_pytest_inner(suite_dir: Path, attempt: int, selected: list[str] | None, env: dict[str, str],
                      timeout_s: int, cancel: threading.Event | None, tag: str = "",
                      deadline: float | None = None) -> tuple[dict[str, tuple[str, float, str]], str]:
    junit = suite_dir / f"junit-attempt-{attempt}{tag}.xml"
    jsonl = suite_dir / f"results-attempt-{attempt}{tag}.jsonl"
    env = {**env, "AUTOTEST_RESULTS_FILE": str(jsonl), "AUTOTEST_ENV_FILE": f"environment{tag}.json"}
    deadline = time.monotonic() + timeout_s if deadline is None else deadline
    not_run = (f"Not run: the suite time limit ({timeout_s}s) was reached before this test finished. "
               "Nothing was verified (suite timed out).")
    if time.monotonic() >= deadline:  # earlier workers of this attempt used the whole limit
        return ({name: ("error", 0.0, not_run) for name in selected or _test_names(suite_dir)},
                f"Execution timed out after {timeout_s}s before these tests started.\n")
    targets = [f"test_generated.py::{name}" for name in selected] if selected else [str(suite_dir)]
    cmd = [sys.executable, "-m", "pytest", *targets, "-c", str(suite_dir / "pytest.ini"),
           "--rootdir", str(suite_dir), f"--junitxml={junit}", "-q", "-rfEs", "--tb=short", "-p", "no:cacheprovider"]
    # A new session makes pytest the leader of its own process group, so a timeout or a cancellation can
    # stop the browsers it launched instead of leaving them running.
    proc = subprocess.Popen(cmd, cwd=suite_dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, start_new_session=True)
    chunks: list[str] = []
    reader = threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True)
    reader.start()
    stopped = None
    while proc.poll() is None:
        if cancel is not None and cancel.is_set():
            stopped = "cancelled"
        elif time.monotonic() > deadline:
            stopped = "timeout"
        if stopped:
            _kill_group(proc)
            break
        time.sleep(0.2)
    reader.join(timeout=10)
    output = "".join(chunks)
    if stopped == "cancelled":
        raise JobCancelled()
    if stopped == "timeout":
        output = f"Execution timed out after {timeout_s}s; the test processes were stopped.\n{output}"
    parsed = parse_junit(junit) if junit.exists() and not stopped else parse_results_jsonl(jsonl)
    if stopped == "timeout":
        for name in selected or _test_names(suite_dir):
            parsed.setdefault(name, ("error", 0.0, not_run))
    return parsed, output


# A pytest process and its browser take about a second to start: a worker gets at least this many tests.
MIN_TESTS_PER_WORKER = 4


def plan_processes(batch: list[str], writing: set[str], workers: int) -> tuple[list[list[str]], list[str]]:
    """Split one attempt's tests into parallel groups of read-only tests and one serial group of tests that change
    data. Tests that change data never run beside other tests: a read-only test could otherwise see a record
    another test is creating, and two tests editing records at once could disturb each other."""
    reads = [n for n in batch if n not in writing]
    writes = [n for n in batch if n in writing]
    count = max(1, min(workers, -(-len(reads) // MIN_TESTS_PER_WORKER))) if reads else 0
    groups = [reads[i::count] for i in range(count)]  # round robin: slow screens spread over the workers
    return groups, writes


def _run_attempt(suite_dir: Path, attempt: int, batch: list[str], whole: bool, writing: set[str], workers: int,
                 env: dict[str, str], timeout_s: int, cancel: threading.Event | None,
                 egress_origin: str | None) -> tuple[dict[str, tuple[str, float, str]], str, dict[str, str]]:
    """Run one attempt: read-only tests in up to `workers` parallel processes, then the tests that change data
    one at a time, within one shared time limit. Returns (results, output, test name -> file tag)."""
    groups, writes = plan_processes(batch, writing, max(1, workers))
    deadline = time.monotonic() + timeout_s
    if len(groups) + bool(writes) == 1:  # one process: the plain file names, as before
        selected = None if whole else (groups[0] if groups else writes)
        parsed, output = _run_pytest(suite_dir, attempt, selected, env, timeout_s, cancel, egress_origin, "",
                                     deadline)
        return parsed, output, {}
    parsed: dict[str, tuple[str, float, str]] = {}
    outputs: list[str] = []
    tags: dict[str, str] = {}
    if groups:
        found: list = [None] * len(groups)

        def work(i: int) -> None:
            try:
                found[i] = _run_pytest(suite_dir, attempt, groups[i], env, timeout_s, cancel, egress_origin,
                                       f"-w{i + 1}", deadline)
            except BaseException as exc:  # noqa: BLE001 - re-raised below, in the caller's thread
                found[i] = exc

        threads = [threading.Thread(target=work, args=(i,), daemon=True) for i in range(len(groups))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        errors = [f for f in found if isinstance(f, BaseException)]
        if errors:
            raise next((e for e in errors if isinstance(e, JobCancelled)), errors[0])
        for i, (part, out) in enumerate(found):
            parsed.update(part)
            outputs.append(f"----- worker {i + 1} of {len(groups)}: {len(groups[i])} read-only tests, in parallel "
                           f"-----\n{out}")
            tags.update({name: f"-w{i + 1}" for name in groups[i]})
    if writes:
        part, out = _run_pytest(suite_dir, attempt, writes, env, timeout_s, cancel, egress_origin, "-writes", deadline)
        parsed.update(part)
        outputs.append(f"----- {len(writes)} tests that change data, one at a time -----\n{out}")
        tags.update({name: "-writes" for name in writes})
    return parsed, "\n".join(outputs), tags


def _suite_origin(suite_dir: Path) -> str | None:
    helpers = suite_dir / "autotest_helpers.py"
    m = re.search(r"^BASE_ORIGIN = ['\"]([^'\"]+)['\"]", helpers.read_text(), re.M) if helpers.exists() else None
    return m.group(1) if m else None


def _egress_events(suite_dir: Path, attempt: int, tag: str = "") -> list[dict]:
    f = suite_dir / f"egress-attempt-{attempt}{tag}.json"
    try:
        return json.loads(f.read_text()) if f.exists() else []
    except ValueError:
        return []


def _attach_egress(log: dict, events: list[dict]) -> list[str]:
    """Add the connections the egress proxy refused while this test ran to its log. Returns their summaries."""
    start, end = log.get("started_at"), log.get("ended_at")
    if start is None or not events:
        return []
    mine = [e for e in events if start - 0.5 <= e["at"] <= (end or float("inf")) + 0.5]
    for e in mine:
        log.setdefault("blocked_requests", []).append({
            "method": "CONNECT", "url": f"http://{e['host']}:{e['port']}/", "reason": f"egress guard: {e['reason']}",
            "resource_type": "other", "same_origin": False, "telemetry": False, "app_write": False})
    return [f"{e['host']}:{e['port']}: {e['reason']}" for e in mine]


def _test_names(suite_dir: Path) -> list[str]:
    source = (suite_dir / "test_generated.py")
    return re.findall(r"^def (test_\w+)\(", source.read_text(), re.M) if source.exists() else []


def _secret_values(suite_dir: Path, env: dict[str, str]) -> list[str]:
    source = suite_dir / "test_generated.py"
    names = set(re.findall(r"secret\(['\"](\w+)['\"]\)", source.read_text())) if source.exists() else set()
    return masking.usable(v for k, v in env.items() if k.startswith("AUTOTEST_CRED_") or k in names)


_TEXT_EVIDENCE = {".xml", ".jsonl", ".json", ".txt", ".html", ".log"}


def _scrub_files(suite_dir: Path, secrets: list[str]) -> None:
    """Second line of defence: the run directory is served to the dashboard, so no text file in it may keep a
    secret value (JUnit XML carries pytest's failure text unfiltered)."""
    if not secrets:
        return
    for path in suite_dir.rglob("*"):
        if path.suffix not in _TEXT_EVIDENCE or not path.is_file():
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        clean = masking.scrub(text, secrets)
        if clean != text:
            path.write_text(clean)


def _merge_environment(suite_dir: Path) -> None:
    """The first attempt's browser settings, with the browser launches of all its processes added up."""
    found = []
    for f in sorted((suite_dir / "artifacts" / "attempt-1").glob("environment*.json")):
        try:
            found.append(json.loads(f.read_text()))
        except ValueError:
            continue
    if not found:
        return
    env = {**found[0], "processes": len(found)}
    if any("browser_launches" in e for e in found):
        env["browser_launches"] = sum(e.get("browser_launches", 0) for e in found)
    (suite_dir / "environment.json").write_text(json.dumps(env))


def _evidence(suite_dir: Path, attempt: int, case_id: str) -> dict:
    folder = suite_dir / "artifacts" / f"attempt-{attempt}"
    log_file = folder / f"{case_id}.json"
    log = json.loads(log_file.read_text()) if log_file.exists() else {}
    rel = lambda p: f"tests/artifacts/attempt-{attempt}/{p.name}" if p.exists() else None  # noqa: E731
    return {"log": log, "screenshot": rel(folder / f"{case_id}.png"), "trace": rel(folder / f"{case_id}.zip"),
            "dom": rel(folder / f"{case_id}.html")}


MAX_RELOGINS = 2  # sign-ins again per execution when tests find the session expired


def execute(
    suite_dir: Path,
    cases: list[TestCase],
    timeout_s: int = 300,
    action_timeout_ms: int = 5000,
    nav_timeout_ms: int = 15000,
    extra_env: dict[str, str] | None = None,
    max_retries: int | None = None,
    write_scope: list[str] | None = None,
    write_mode: str = "",
    origin: str = "",
    script_index: dict[str, int] | None = None,
    cancel: threading.Event | None = None,
    workers: int = 1,
    refresh_session: Callable[[], bool] | None = None,
) -> tuple[list[TestResult], str]:
    """Run all cases, then re-run only transient failures (default 1 retry, AUTOTEST_RETRIES).

    With `workers` > 1 the read-only tests of an attempt run in that many parallel processes (each with its own
    browser and egress guard); tests that change data always run afterwards, one at a time.

    Outcomes are never optimistic:
    * a case that needs server writes is not run in read-only mode and is reported 'blocked';
    * a case during which the guard blocked a first-party write is 'blocked', whatever pytest said,
      because its result cannot be trusted;
    * a bot challenge makes the case 'blocked';
    * a case that fails and later passes is passed + flaky.
    Every attempt keeps its own screenshot, log and (for failures) Playwright trace under artifacts/attempt-N/.

    Tests that land on the login page are blocked as "session expired". With `refresh_session` (the session has
    a saved credential) AutoTest signs in again, rewrites the session file and re-runs just those tests, at most
    MAX_RELOGINS times; a test that still finds itself signed out stays blocked, never passed.
    """
    retries = int(os.getenv("AUTOTEST_RETRIES", "1")) if max_retries is None else max_retries
    clean_previous_outputs(suite_dir)
    egress_origin = origin or _suite_origin(suite_dir)
    names = {c.id: "test_" + c.id.replace("-", "_") for c in cases}
    history: dict[str, list[dict]] = {c.id: [] for c in cases}
    outputs: list[str] = []
    test_env = write_mode == "test_env"
    lifecycle_ids = {c.id for c in cases if any(s.action == "lifecycle" for s in c.steps)}
    not_run = {c.id for c in cases
               if (c.id in lifecycle_ids and not test_env) or (c.requires_writes and not (write_scope or test_env))}
    runnable = [c for c in cases if c.id not in not_run]
    writing = {names[c.id] for c in runnable if c.id in lifecycle_ids or c.requires_writes}
    selected: list[str] | None = [names[c.id] for c in runnable] if not_run else None
    last_attempt, relogins, attempt = retries + 1, 0, 0
    while attempt < last_attempt:
        attempt += 1
        if selected == []:
            break
        artifacts = suite_dir / "artifacts" / f"attempt-{attempt}"
        artifacts.mkdir(parents=True, exist_ok=True)
        env = {**_child_env(artifacts, action_timeout_ms, nav_timeout_ms, write_scope, write_mode), **(extra_env or {})}
        pin = tlspin.launch_args(origin) if origin else []
        if pin:  # a listed server (AUTOTEST_TLS_NAME_EXCEPTIONS): its one verified certificate key
            env["AUTOTEST_CERT_PIN"] = pin[0].split("=", 1)[1]
        batch = selected if selected is not None else [names[c.id] for c in runnable]
        parsed, output, tags = _run_attempt(suite_dir, attempt, batch, selected is None, writing, workers, env,
                                            timeout_s, cancel, egress_origin)
        egress = {tag: _egress_events(suite_dir, attempt, tag) for tag in {"", *tags.values()}}
        retrying = attempt > 1
        outputs.append(f"===== attempt {attempt}" + (f" (retrying {len(selected)} transient failures)"
                                                      if retrying else "") + f" =====\n{output}")
        for case in runnable:
            if selected is not None and names[case.id] not in selected:
                continue
            outcome, seconds, message = parsed.get(names[case.id], ("error", 0.0, "Test did not run (see pytest output)."))
            evidence = _evidence(suite_dir, attempt, case.id)
            refused = _attach_egress(evidence["log"], egress[tags.get(names[case.id], "")])
            if evidence["log"].get("crashed") and outcome in ("failed", "error"):
                message = f"AUTOTEST_BROWSER_CRASH: the browser page crashed during the test. {message}".strip()
            writes = logclass.app_writes_blocked(evidence["log"])
            if refused and outcome in ("failed", "error"):
                was = outcome
                outcome = "blocked"
                message = (f"Not verified: the egress guard refused a connection to an internal or link-local "
                           f"address ({refused[0]}). Pytest result was '{was}'" + (f": {message}" if message else "."))
            elif writes and outcome in ("passed", "failed", "error"):
                was = outcome
                outcome = "blocked"
                message = (f"Not verified: the page tried a server write that the safety guard blocked "
                           f"({writes[0]}). Pytest result was '{was}'" + (f": {message}" if message else "."))
            cleanup = evidence["log"].get("cleanup") or []
            left = [c["name"] for c in cleanup if not c.get("removed")]
            removed = [c["name"] for c in cleanup if c.get("removed")]
            if left:
                message = (f"{message} " if message else "") + (
                    f"Left behind: AutoTest could not remove its own test record(s) {', '.join(left)}; "
                    "please delete them by hand.")
            elif removed and outcome != "passed":
                message = (f"{message} " if message else "") + f"Cleanup removed the test record(s) {', '.join(removed)}."
            history[case.id].append({"attempt": attempt, "outcome": outcome, "duration_s": round(seconds, 2),
                                     "message": message, **evidence})
        selected = [names[c.id] for c in runnable
                    if history[c.id] and history[c.id][-1]["outcome"] in ("failed", "error")
                    and is_transient(history[c.id][-1]["message"])
                    and not history[c.id][-1]["message"].startswith("Not run:")]  # the suite limit was spent
        expired = [names[c.id] for c in runnable if history[c.id] and history[c.id][-1]["outcome"] == "blocked"
                   and "AUTOTEST_BLOCKED[session_expired]" in (history[c.id][-1]["message"] or "")
                   and (selected is None or names[c.id] not in selected)]
        if expired and refresh_session and relogins < MAX_RELOGINS:
            relogins += 1
            renewed = refresh_session()
            outputs.append(f"===== the session expired during {len(expired)} test(s); signing in again with the "
                           f"saved credential {'worked' if renewed else 'FAILED'} =====")
            if renewed:
                selected = [*(selected or []), *expired]
                last_attempt += 1  # this extra attempt is for the re-signed-in tests, not a retry
        if not selected:
            break
    # Values of saved credentials (AUTOTEST_CRED_*) and of every variable the tests read with secret() never
    # reach the output, messages or the report (also not URL-encoded or JSON-escaped).
    secrets = _secret_values(suite_dir, {**_child_env(suite_dir, 0, 0), **(extra_env or {})})

    def scrub(text: str) -> str:
        return masking.scrub(text, secrets)

    output = scrub("\n".join(outputs) or "No test was run.")
    for attempts in history.values():
        for a in attempts:
            a["message"] = scrub(a.get("message") or "")
    (suite_dir / "pytest_output.txt").write_text(output)
    _scrub_files(suite_dir, secrets)
    _merge_environment(suite_dir)

    results: list[TestResult] = []
    for case in cases:
        line = (script_index or {}).get(names[case.id])
        if case.id in not_run:
            results.append(TestResult(
                test_case_id=case.id, outcome="blocked", attempts=0, failure_kind="blocked", script_line=line,
                message="Not run: this case creates, edits and deletes its own record and needs test-environment "
                        "mode." if case.id in lifecycle_ids else
                        "Not run: this case changes server state and needs approved write mode with its paths in "
                        "the write scope. Read-only mode cannot verify it."))
            continue
        attempts = history[case.id]
        final = attempts[-1]
        log = final.pop("log")
        for a in attempts:
            a.pop("log", None)
        events = logclass.classify(log, origin) if origin else []
        failed_before = any(a["outcome"] in ("failed", "error") for a in attempts[:-1])
        message = final["message"] or (attempts[0]["message"] if failed_before else "")
        results.append(TestResult(
            test_case_id=case.id, outcome=final["outcome"], duration_s=round(sum(a["duration_s"] for a in attempts), 2),
            message=redact(scrub(message)),
            screenshot=final["screenshot"], trace=final["trace"] or next((a["trace"] for a in attempts if a["trace"]), None),
            dom=final.get("dom"),
            console=[f"[{e['category']}] {e['message']}" + (f" (x{e['count']})" if e["count"] > 1 else "")
                     for e in events][:40],
            page_errors=[redact(scrub(e)) for e in log.get("page_errors", [])[:20]],
            attempts=len(attempts), flaky=final["outcome"] == "passed" and failed_before, history=attempts,
            failure_kind="" if final["outcome"] == "passed" else
            ("blocked" if final["outcome"] == "blocked" and "AUTOTEST_BLOCKED" not in message else
             logclass.failure_kind(message)),
            log_events=events[:60], log_summary=logclass.summary(events), script_line=line,
        ))
    return results, output
