"""Offline tests for AI chunking, response caching, and interruption recovery."""

import sqlite3

import pytest

from src.qa_analyst.ai.batch_manager import (
    AIBatchLimitError,
    AIBatchManager,
    BatchManagerConfig,
    ScreenBatchInput,
)


def test_batches_records_by_screen_and_respects_configured_limits(tmp_path):
    manager = AIBatchManager(BatchManagerConfig(tmp_path / "progress.sqlite", max_records_per_batch=2))
    calls = []

    def worker(screen_key, records):
        calls.append((screen_key, records))
        return f"response:{screen_key}:{len(records)}"

    results = manager.run(
        [ScreenBatchInput("Admin/Users", ("a", "b", "c", "d", "e")), ScreenBatchInput("Admin/Roles", ("r1",))],
        worker,
        model="model-a",
        operation="missing-scenarios-v1",
        run_id="run-1",
    )

    assert len(results) == 4
    assert [len(records) for _, records in calls] == [2, 2, 1, 1]
    assert [key for key, _ in calls] == ["Admin/Users"] * 3 + ["Admin/Roles"]
    assert all(not item.from_cache for item in results)


def test_completed_progress_and_cache_avoid_repeated_calls(tmp_path):
    database = tmp_path / "progress.sqlite"
    manager = AIBatchManager(BatchManagerConfig(database, max_records_per_batch=10))
    calls = []
    source = [ScreenBatchInput("M/S", ("scenario-A", "scenario-B"))]

    def worker(screen_key, records):
        calls.append(records)
        return "same json response"

    first = manager.run(source, worker, model="model-a", operation="operation-1", run_id="stable-run")
    resumed = AIBatchManager(BatchManagerConfig(database)).run(
        source, worker, model="model-a", operation="operation-1", run_id="stable-run"
    )

    assert len(calls) == 1
    assert first[0].response == resumed[0].response
    assert resumed[0].from_cache is True


def test_cache_invalidates_on_source_model_operation_and_version_change(tmp_path):
    database = tmp_path / "progress.sqlite"
    source = [ScreenBatchInput("M/S", ("source-A",))]
    calls = []

    def worker(screen_key, records):
        calls.append(records)
        return f"response-{len(calls)}"

    manager = AIBatchManager(BatchManagerConfig(database))
    manager.run(source, worker, model="model-a", operation="operation-1", run_id="same-run")
    manager.run(source, worker, model="model-b", operation="operation-1", run_id="same-run")
    manager.run(source, worker, model="model-b", operation="operation-2", run_id="same-run")
    versioned = AIBatchManager(BatchManagerConfig(database, cache_version="2"))
    versioned.run(source, worker, model="model-b", operation="operation-2", run_id="same-run")
    changed_source = [ScreenBatchInput("M/S", ("source-B",))]
    versioned.run(changed_source, worker, model="model-b", operation="operation-2", run_id="same-run")

    assert len(calls) == 5


def test_failed_batch_resumes_and_reuses_already_completed_work(tmp_path):
    database = tmp_path / "progress.sqlite"
    config = BatchManagerConfig(database, max_records_per_batch=1)
    screens = [ScreenBatchInput("M/S", ("first", "second"))]
    manager = AIBatchManager(config)
    calls = []

    def fail_second(screen_key, records):
        calls.append(records[0])
        if records[0] == "second":
            raise RuntimeError("interrupted")
        return "first response"

    with pytest.raises(RuntimeError, match="interrupted"):
        manager.run(screens, fail_second, model="model", operation="op", run_id="resume-run")
    assert calls == ["first", "second"]

    resumed_calls = []

    def complete(screen_key, records):
        resumed_calls.append(records[0])
        return "second response"

    results = AIBatchManager(config).run(screens, complete, model="model", operation="op", run_id="resume-run")
    assert resumed_calls == ["second"]
    assert [item.response for item in results] == ["first response", "second response"]
    assert results[0].from_cache is True


def test_batch_limit_stops_new_calls_and_duplicate_screen_keys_are_rejected(tmp_path):
    manager = AIBatchManager(BatchManagerConfig(tmp_path / "progress.sqlite", max_records_per_batch=1, max_batches_per_run=1))
    calls = []

    with pytest.raises(AIBatchLimitError):
        manager.run([ScreenBatchInput("M/S", ("a", "b"))], lambda *_: calls.append(1) or "response",
                    model="model", operation="op")
    assert calls == [1]
    with pytest.raises(ValueError, match="unique"):
        manager.run([ScreenBatchInput("M/S", ("a",)), ScreenBatchInput("M/S", ("b",))],
                    lambda *_: "response", model="model", operation="op")


def test_progress_database_does_not_store_submitted_input_text(tmp_path):
    database = tmp_path / "progress.sqlite"
    manager = AIBatchManager(BatchManagerConfig(database))
    manager.run([ScreenBatchInput("M/S", ("confidential original scenario",))],
                lambda *_: "safe abstract response", model="model", operation="op")

    with sqlite3.connect(database) as connection:
        stored = " ".join(str(value) for table in ("batch_progress", "response_cache")
                           for row in connection.execute(f"SELECT * FROM {table}") for value in row)
    assert "confidential original scenario" not in stored
    assert "safe abstract response" in stored
