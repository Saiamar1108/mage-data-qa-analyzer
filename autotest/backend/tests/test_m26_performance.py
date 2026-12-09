"""Phase 7k: faster execution without weaker results.

* read-only tests run in parallel processes; tests that change data run afterwards, one at a time;
* a test whose write the safety guard blocked stops at once (it ends BLOCKED either way) instead of waiting out
  its remaining timeouts.
"""
import json
import threading
import time

import pytest

from app import executor
from app.codegen import build_suite
from app.executor import JobCancelled, execute, plan_processes
from app.explorer import explore
from app.generator import generate
from app.models import RunStage, TestCase, TestStep
from app.safety import validate_target


def _case(case_id, writes=False):
    return TestCase(id=case_id, screen_id="S01", title=case_id, category="positive", expected_result="x",
                    requires_writes=writes, steps=[TestStep(action="goto", screen_id="S01")])


# ---- planning -----------------------------------------------------------------------------
def test_plan_keeps_writes_apart_and_every_test_once():
    names = [f"test_TC_{i:03d}" for i in range(1, 21)]
    writing = {"test_TC_003", "test_TC_010"}
    groups, writes = plan_processes(names, writing, workers=4)
    assert writes == ["test_TC_003", "test_TC_010"]
    assert len(groups) == 4 and not any(writing & set(g) for g in groups)
    assert sorted(n for g in groups for n in g) == sorted(set(names) - writing)


def test_plan_does_not_start_a_worker_for_a_handful_of_tests():
    groups, writes = plan_processes(["a", "b", "c"], set(), workers=4)
    assert groups == [["a", "b", "c"]] and writes == []
    groups, _ = plan_processes([f"t{i}" for i in range(9)], set(), workers=8)
    assert len(groups) == 3  # at least MIN_TESTS_PER_WORKER (4) each, rounded up
    assert plan_processes(["w"], {"w"}, workers=4) == ([], ["w"])


# ---- execution with a hand-written suite (no browser) ---------------------------------------------
_SUITE = '''import json, os, pathlib, time
LOG = pathlib.Path(__file__).parent / "timeline.jsonl"
def _mark(name, seconds):
    start = time.time()
    time.sleep(seconds)
    with LOG.open("a") as f:
        f.write(json.dumps({"name": name, "pid": os.getpid(), "start": start, "end": time.time()}) + "\\n")
'''


def _suite(tmp_path, reads, writes, seconds=0.4, extra=""):
    suite = tmp_path / "tests"
    suite.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n")
    body = _SUITE + extra
    for i in range(1, reads + writes + 1):
        body += f"def test_TC_{i:03d}():\n    _mark('TC-{i:03d}', {seconds})\n"
    (suite / "test_generated.py").write_text(body)
    cases = [_case(f"TC-{i:03d}", writes=i > reads) for i in range(1, reads + writes + 1)]
    return suite, cases


def _timeline(suite):
    return [json.loads(line) for line in (suite / "timeline.jsonl").read_text().splitlines()]


def test_read_only_tests_run_in_parallel_and_writes_after_them(tmp_path):
    suite, cases = _suite(tmp_path, reads=12, writes=2)
    results, output = execute(suite, cases, max_retries=0, workers=3, write_mode="test_env")
    assert [r.outcome for r in results] == ["passed"] * 14
    rows = {r["name"]: r for r in _timeline(suite)}
    read_pids = {rows[f"TC-{i:03d}"]["pid"] for i in range(1, 13)}
    write_pids = {rows["TC-013"]["pid"], rows["TC-014"]["pid"]}
    assert len(read_pids) == 3 and len(write_pids) == 1 and not read_pids & write_pids
    last_read = max(rows[f"TC-{i:03d}"]["end"] for i in range(1, 13))
    assert min(rows["TC-013"]["start"], rows["TC-014"]["start"]) >= last_read  # never beside another test
    assert rows["TC-014"]["start"] >= rows["TC-013"]["end"]  # and one at a time
    # the 12 reads did not run one after another: measured on the tests' own clock, so process start-up and a
    # busy machine do not decide it (one after another they would span at least 12 x 0.4 s)
    reads = [rows[f"TC-{i:03d}"] for i in range(1, 13)]
    assert last_read - min(r["start"] for r in reads) < 12 * 0.4 * 0.75
    assert any(a["pid"] != b["pid"] and a["start"] < b["end"] and b["start"] < a["end"] for a in reads for b in reads)
    assert "worker 1 of 3" in output and "2 tests that change data, one at a time" in output
    assert (suite / "junit-attempt-1-w1.xml").exists() and (suite / "junit-attempt-1-writes.xml").exists()


def test_one_worker_keeps_the_single_process_layout(tmp_path):
    suite, cases = _suite(tmp_path, reads=6, writes=0, seconds=0)
    results, output = execute(suite, cases, max_retries=0, workers=1)
    assert all(r.outcome == "passed" for r in results)
    assert len({r["pid"] for r in _timeline(suite)}) == 1
    assert (suite / "junit-attempt-1.xml").exists() and "worker" not in output


def test_retries_and_failures_are_reported_per_test_across_workers(tmp_path):
    extra = ('MARK = pathlib.Path(__file__).parent / "seen"\n'
             "def test_TC_020():\n"
             "    if not MARK.exists():\n"
             "        MARK.write_text('1')\n"
             "        raise TimeoutError('Locator.click: Timeout 5000ms exceeded')\n"
             "def test_TC_021():\n"
             "    assert False, 'Expected 3 items'\n")
    suite, cases = _suite(tmp_path, reads=8, writes=0, seconds=0, extra=extra)
    cases += [_case("TC-020"), _case("TC-021")]
    results, output = execute(suite, cases, max_retries=1, workers=2)
    r = {x.test_case_id: x for x in results}
    assert r["TC-020"].outcome == "passed" and r["TC-020"].flaky and r["TC-020"].attempts == 2
    assert r["TC-021"].outcome == "failed" and "Expected 3 items" in r["TC-021"].message
    assert all(r[f"TC-{i:03d}"].outcome == "passed" for i in range(1, 9))


def test_the_time_limit_is_shared_and_unstarted_writes_are_not_run(tmp_path):
    suite, cases = _suite(tmp_path, reads=8, writes=1, seconds=3)
    results, output = execute(suite, cases, max_retries=0, workers=2, timeout_s=4, write_mode="test_env")
    by_id = {r.test_case_id: r for r in results}
    assert by_id["TC-009"].outcome == "error" and by_id["TC-009"].message.startswith("Not run:")
    assert all(r.outcome in ("passed", "error") for r in results)
    assert not any(r.outcome == "passed" for r in results if r.message.startswith("Not run"))
    assert "timed out" in output


def test_cancel_stops_every_worker(tmp_path):
    suite, cases = _suite(tmp_path, reads=12, writes=0, seconds=20)
    cancel = threading.Event()
    threading.Timer(2, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        execute(suite, cases, max_retries=0, workers=3, cancel=cancel)
    assert time.monotonic() - started < 15


def test_environment_adds_up_browser_launches(tmp_path):
    folder = tmp_path / "artifacts" / "attempt-1"
    folder.mkdir(parents=True)
    (folder / "environment-w1.json").write_text(json.dumps({"browser": "chromium", "browser_launches": 1}))
    (folder / "environment-w2.json").write_text(json.dumps({"browser": "chromium", "browser_launches": 2}))
    executor._merge_environment(tmp_path)
    env = json.loads((tmp_path / "environment.json").read_text())
    assert env == {"browser": "chromium", "browser_launches": 3, "processes": 2}


# ---- browser: a blocked write stops the test at once ----------------------------------------------
@pytest.fixture(scope="module")
def shop(demo_url, tmp_path_factory):
    target = validate_target(demo_url, authorized=False)
    out = tmp_path_factory.mktemp("shop26")
    screens = explore(target.url, target.origin, out / "screens", max_screens=20, write_scope=["/cart/*"])
    screens, cases, _ = generate(screens, designer=None)
    return target, out, screens, cases


def test_a_blocked_write_stops_the_test_at_once(shop):
    """Before: the guard aborted 'Add to cart', then the test waited ~5 s for a cart count that could not change
    and only then became BLOCKED. Now it stops at the next settle with the same outcome."""
    target, out, screens, cases = shop
    add = next(c for c in cases if "increases 'Cart' by 1" in c.title)
    sneaky = add.model_copy(update={"requires_writes": False})  # not flagged: the runtime guard catches it
    suite = build_suite([sneaky], screens, target.origin, out / "stop")
    results, _ = execute(suite, [sneaky], timeout_s=120, write_scope=[], origin=target.origin, max_retries=0)
    result = results[0]
    assert result.outcome == "blocked" and result.failure_kind == "blocked"
    assert "safety guard blocked" in result.message and "POST /cart/add" in result.message
    assert result.duration_s < 4, result.duration_s
    log = json.loads((suite / "artifacts" / "attempt-1" / f"{add.id}.json").read_text())
    assert any(b["app_write"] for b in log["blocked_requests"])


def test_parallel_run_of_a_generated_suite_matches_a_serial_run(shop):
    """Same outcomes, case by case, with 1 and with 3 workers (read-only mode, real browser)."""
    target, out, screens, cases = shop
    chosen = [c for c in cases if not c.requires_writes][:12]
    outcomes = {}
    for workers in (1, 3):
        suite = build_suite(chosen, screens, target.origin, out / f"par{workers}")
        results, _ = execute(suite, chosen, timeout_s=300, write_scope=[], origin=target.origin, workers=workers)
        outcomes[workers] = {r.test_case_id: r.outcome for r in results}
        env = json.loads((suite / "environment.json").read_text())
        assert env["processes"] == workers and env["browser_launches"] >= workers
    assert outcomes[1] == outcomes[3]


# ---- API: an unchanged run is not rebuilt for every poll ------------------------------------------
def test_unchanged_run_answers_304_and_any_change_gives_a_new_copy(api):
    client, main = api
    rid = main.store.create_run("http://127.0.0.1:9/", "rule", 5, None, {"write_mode": "read_only"})
    main.store.save_test_cases(rid, [_case(f"TC-{i:03d}") for i in range(1, 6)])
    first = client.get(f"/api/runs/{rid}")
    tag = first.headers["etag"]
    assert first.status_code == 200 and first.headers["cache-control"] == "no-cache"
    again = client.get(f"/api/runs/{rid}", headers={"If-None-Match": tag})
    assert again.status_code == 304 and again.content == b""

    changes = [
        lambda: client.post(f"/api/runs/{rid}/test-cases/status", json={"status": "approved", "ids": ["TC-002"]}),
        lambda: main.store.set_stage(rid, RunStage.AWAITING_REVIEW, "ready"),
        lambda: main.store.set_summary(rid, {"x": 1}),
        lambda: main.store.delete_test_cases(rid, ["TC-005"]),
        lambda: main.store.save_results(rid, []),
        lambda: main.store.save_screens(rid, []),
        lambda: main.store.set_connections(rid, []),
    ]
    for change in changes:
        change()
        fresh = client.get(f"/api/runs/{rid}", headers={"If-None-Match": tag})
        assert fresh.status_code == 200 and fresh.headers["etag"] != tag
        tag = fresh.headers["etag"]
    cases = {c["id"]: c["status"] for c in fresh.json()["test_cases"]}
    assert cases["TC-002"] == "approved" and cases["TC-001"] != "approved" and "TC-005" not in cases


def test_bulk_status_changes_hundreds_of_cases_in_one_transaction(api):
    client, main = api
    rid = main.store.create_run("http://127.0.0.1:9/", "rule", 5, None, {"write_mode": "read_only"})
    main.store.save_test_cases(rid, [_case(f"TC-{i:03d}") for i in range(1, 751)])
    before = main.store.get_run(rid)["version"]
    ids = [f"TC-{i:03d}" for i in range(1, 301)] + ["TC-999"]  # an unknown id is ignored
    r = client.post(f"/api/runs/{rid}/test-cases/status", json={"status": "approved", "ids": ids})
    assert r.json() == {"changed": 300}
    assert main.store.get_run(rid)["version"] == before + 1  # one write, not 300
    approved = [c.id for c in main.store.get_test_cases(rid) if c.status.value == "approved"]
    assert approved == [f"TC-{i:03d}" for i in range(1, 301)]


# ---- exploration: control probes side by side ------------------------------------------------------
def _signature(screens):
    return [(s.id, s.kind, s.path, s.trigger_label, s.trigger_action, s.trigger_value, s.fingerprint,
             tuple(s.appeared), tuple(s.disappeared)) for s in screens]


def test_full_coverage_probes_side_by_side_find_exactly_what_one_at_a_time_finds(demo_url, tmp_path):
    """Same screens, ids, fingerprints and observed effects with 1 and 4 probe contexts, and faster."""
    target = validate_target(demo_url, authorized=False)
    found, seconds = {}, {}
    for workers in (1, 4):
        started = time.monotonic()
        found[workers] = explore(target.url, target.origin, tmp_path / f"w{workers}", max_screens=14,
                                 coverage="full", probe_workers=workers, time_budget_s=600)
        seconds[workers] = time.monotonic() - started
    assert any(s.kind == "state" for s in found[1])
    assert _signature(found[1]) == _signature(found[4])
    assert seconds[4] < seconds[1], seconds


def test_a_probe_that_writes_is_told_apart_from_its_neighbours(tmp_path):
    """Four probes side by side, one of which posts (a neutral label, so only the guard can tell): only that control is marked as a write."""
    import http.server
    import socket
    import socketserver

    page = (b"<html><body><h1>Panel</h1><p id=msg>idle</p>"
            b"<button onclick=\"document.getElementById('msg').textContent='Shown A'\">Show A</button>"
            b"<button onclick=\"document.getElementById('msg').textContent='Shown B'\">Show B</button>"
            b"<button onclick=\"fetch('/api/save',{method:'POST',body:'{}'})\">Preview</button>"
            b"<button onclick=\"document.getElementById('msg').textContent='Shown C'\">Show C</button>"
            b"</body></html>")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.TCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        target = validate_target(f"http://127.0.0.1:{port}/", authorized=False)
        screens = explore(target.url, target.origin, tmp_path, max_screens=10, coverage="full", probe_workers=4,
                          time_budget_s=300)
    finally:
        server.shutdown()
    buttons = {e.label: e for e in screens[0].elements if e.kind == "button"}
    assert buttons["Preview"].writes
    assert not any(buttons[f"Show {x}"].writes for x in "ABC")
    states = {s.trigger_label: s for s in screens if s.kind == "state"}
    assert {"Show A", "Show B", "Show C"} <= set(states) and "Preview" not in states
    assert "Shown B" in states["Show B"].appeared
