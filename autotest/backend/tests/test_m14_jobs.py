"""Phase 5: persistent job queue, workers, leases, cancellation, restart/crash recovery, process cleanup."""

import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app import executor, jobs
from app.config import get_settings
from app.db import Store
from app.jobs import JobCancelled, JobQueue, QueueFull, RunBusy
from app.models import RunStage
from app.pipeline import Pipeline
from app.worker import Worker

BACKEND = Path(__file__).resolve().parent.parent


def _wait(pred, timeout=20.0, step=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return False


@pytest.fixture()
def env(data_dir):
    settings = get_settings()
    store = Store(settings.data_dir / "autotest.sqlite3")
    queue = JobQueue(store.path, max_running=1, max_queued=3)
    return store, queue, Pipeline(settings, store, None, queue)


def _run(store, stage=RunStage.AWAITING_REVIEW):
    rid = store.create_run("http://127.0.0.1:9/", "heuristic", 3)
    store.set_stage(rid, stage)
    return rid


def _fake_stage(seconds=0.0, fail=False):
    """Stand-in for explore/generate: honours checkpoints like the real stages do."""
    def stage(self, run_id, checkpoint):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            checkpoint.check()
            time.sleep(0.05)
        if fail:
            raise ValueError("site unreachable")
        self.store.set_stage(run_id, RunStage.AWAITING_REVIEW, "done")
    return stage


# ---- queue rules --------------------------------------------------------------------------
def test_one_active_job_per_run_fifo_and_bounded_queue(env):
    store, queue, _ = env
    a, b, c, d = (_run(store) for _ in range(4))
    queue.enqueue(a, "discover")
    with pytest.raises(RunBusy):
        queue.enqueue(a, "execute")  # never processed twice
    queue.enqueue(b, "discover")
    queue.enqueue(c, "discover")
    with pytest.raises(QueueFull):
        queue.enqueue(d, "discover")
    assert queue.active(c)["position"] == 3
    assert queue.claim("w1")["run_id"] == a  # oldest first


def test_concurrency_limit_holds_across_workers(env):
    store, queue, _ = env  # max_running=1
    a, b = _run(store), _run(store)
    queue.enqueue(a, "discover")
    queue.enqueue(b, "discover")
    first = queue.claim("worker-A")
    assert first and queue.claim("worker-B") is None  # another process cannot exceed the global limit
    queue.finish(first["id"], "worker-A", "succeeded")
    assert queue.claim("worker-B")["run_id"] == b


def test_expired_lease_fails_the_job_and_the_lost_worker_cannot_record_success(env):
    store, queue, pipeline = env
    rid = _run(store, RunStage.EXPLORING)
    queue.enqueue(rid, "discover")
    job = queue.claim("crashed-worker")
    with sqlite3.connect(store.path) as db:  # the worker died: no heartbeat renewed the lease
        db.execute("UPDATE jobs SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (job["id"],))
    Worker(pipeline).recover()
    assert store.get_run(rid)["stage"] == "failed" and "stopped responding" in store.get_run(rid)["error"]
    assert queue.history(rid)[0]["state"] == "failed"
    assert queue.heartbeat(job["id"], "crashed-worker") is True  # told to stop
    assert queue.finish(job["id"], "crashed-worker", "succeeded") is False  # not overwritten
    assert queue.claim("other") is None  # and not retried automatically


# ---- workers --------------------------------------------------------------------------------
def test_worker_runs_jobs_and_records_failures(env, monkeypatch):
    store, queue, pipeline = env
    ok, bad = _run(store, RunStage.QUEUED), _run(store, RunStage.QUEUED)
    monkeypatch.setattr(Pipeline, "_discover", _fake_stage())
    queue.enqueue(ok, "discover")
    worker = Worker(pipeline, poll_s=0.05).start()
    try:
        assert _wait(lambda: store.get_run(ok)["stage"] == "awaiting_review")
        monkeypatch.setattr(Pipeline, "_discover", _fake_stage(fail=True))
        queue.enqueue(bad, "discover")
        assert _wait(lambda: store.get_run(bad)["stage"] == "failed")
        assert "site unreachable" in store.get_run(bad)["error"]
        assert _wait(lambda: [j["state"] for j in queue.history(bad)] == ["failed"])
        assert [j["state"] for j in queue.history(ok)] == ["succeeded"]
    finally:
        worker.stop(grace_s=1)


def test_cancel_queued_and_running_jobs(env, monkeypatch):
    store, queue, pipeline = env
    monkeypatch.setattr(jobs, "LEASE_S", 60)  # default lease: cancellation must not wait for the 15 s heartbeat
    monkeypatch.setattr(Pipeline, "_discover", _fake_stage(seconds=30))
    running, waiting = _run(store, RunStage.QUEUED), _run(store, RunStage.COMPLETED)
    queue.enqueue(running, "discover")
    worker = Worker(pipeline, poll_s=0.05).start()
    try:
        assert _wait(lambda: (queue.active(running) or {}).get("state") == "running")
        queue.enqueue(waiting, "execute", prev_stage="completed")
        assert pipeline.cancel(waiting) == "cancelled"  # had not started: earlier stage restored
        assert store.get_run(waiting)["stage"] == "completed"
        started = time.monotonic()
        assert pipeline.cancel(running) == "cancelling"
        assert _wait(lambda: store.get_run(running)["stage"] == "failed", timeout=10)
        assert time.monotonic() - started < 3
        assert "Cancelled while running" in store.get_run(running)["error"]
        assert _wait(lambda: queue.history(running)[0]["state"] == "cancelled")
        with pytest.raises(RuntimeError):
            pipeline.cancel(running)  # nothing left to cancel
    finally:
        worker.stop(grace_s=1)


def test_worker_shutdown_cancels_unfinished_jobs_after_the_grace_period(env, monkeypatch):
    store, queue, pipeline = env
    monkeypatch.setattr(Pipeline, "_discover", _fake_stage(seconds=30))
    rid = _run(store, RunStage.QUEUED)
    queue.enqueue(rid, "discover")
    worker = Worker(pipeline, poll_s=0.05).start()
    assert _wait(lambda: (queue.active(rid) or {}).get("state") == "running")
    worker.stop(grace_s=0.5)
    assert "worker shut down" in store.get_run(rid)["error"]
    assert queue.history(rid)[0]["state"] == "cancelled"


def test_shutdown_during_a_claim_still_cancels_the_claimed_job(env, monkeypatch):
    """Regression (was flaky): stop() arriving after a job is claimed but before the loop registers it."""
    store, queue, pipeline = env
    monkeypatch.setattr(Pipeline, "_discover", _fake_stage(seconds=30))
    claimed = threading.Event()
    real_claim = queue.claim

    def slow_claim(wid):
        job = real_claim(wid)
        if job:
            claimed.set()
            time.sleep(0.3)  # stop() lands here, before the job thread exists
        return job

    monkeypatch.setattr(queue, "claim", slow_claim)
    rid = _run(store, RunStage.QUEUED)
    queue.enqueue(rid, "discover")
    worker = Worker(pipeline, poll_s=0.05).start()
    assert claimed.wait(5)
    started = time.monotonic()
    worker.stop(grace_s=0.2)
    assert time.monotonic() - started < 10
    assert "worker shut down" in (store.get_run(rid)["error"] or "")
    assert queue.history(rid)[0]["state"] == "cancelled"


def test_queued_jobs_survive_a_restart(env, monkeypatch):
    store, queue, pipeline = env
    rid = _run(store, RunStage.QUEUED)
    queue.enqueue(rid, "discover")
    del pipeline, queue  # "process exits" with the job still queued
    monkeypatch.setattr(Pipeline, "_discover", _fake_stage())
    settings = get_settings()
    store2 = Store(settings.data_dir / "autotest.sqlite3")
    worker = Worker(Pipeline(settings, store2, None, JobQueue(store2.path)), poll_s=0.05).start()
    try:
        assert _wait(lambda: store2.get_run(rid)["stage"] == "awaiting_review")
    finally:
        worker.stop(grace_s=1)


# ---- process cleanup ----------------------------------------------------------------------
_SPAWNER = '''
import os, subprocess, sys, time
def test_spawns_a_child():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(os.environ["PID_FILE"], "w").write(str(child.pid))
    time.sleep(120)
'''


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a killed child may linger as a zombie until reaped by init; treat zombies as gone
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


@pytest.mark.parametrize("how", ["cancel", "timeout"])
def test_cancel_and_timeout_kill_the_whole_process_group(tmp_path, how):
    """Before: only pytest was killed on timeout and the browsers it started kept running."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_generated.py").write_text(_SPAWNER)
    pid_file = tmp_path / "child.pid"
    env = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}, "PID_FILE": str(pid_file)}
    cancel = threading.Event()
    if how == "cancel":
        threading.Timer(3, cancel.set).start()
        with pytest.raises(JobCancelled):
            executor._run_pytest(tmp_path, 1, None, env, timeout_s=60, cancel=cancel)
    else:
        _, output = executor._run_pytest(tmp_path, 1, None, env, timeout_s=3)
        assert "timed out" in output
    child = int(pid_file.read_text())
    assert _wait(lambda: not _alive(child), timeout=10), f"child {child} survived"


def test_separate_worker_process_runs_a_job_and_stops_on_sigterm(env, demo_url, monkeypatch):
    """`python -m app.worker` as its own process, with the API's embedded worker off."""
    store, queue, pipeline = env
    rid = pipeline.start(demo_url, False, "heuristic", 3)  # only enqueues
    assert store.get_run(rid)["stage"] == "queued"
    proc = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=BACKEND, env={**os.environ},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert _wait(lambda: store.get_run(rid)["stage"] == "awaiting_review", timeout=120), store.get_run(rid)
        assert queue.history(rid)[0]["state"] == "succeeded"
        assert store.get_test_cases(rid)
    finally:
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=40) == 0
