import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest

from ThematicAtlases.run_store import AtlasRunStore, IncompatibleRunStoreError


def test_run_store_creates_normalized_versioned_schema(tmp_path):
    path = tmp_path / "atlas_run.sqlite3"
    store = AtlasRunStore(path)
    store.create_run(
        run_id="01JTEST",
        atlas_id="atlas-lung",
        schema_version="1.0",
        config={"queries": ["lung"]},
    )

    with sqlite3.connect(path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "schema_migrations",
            "run",
            "stage_state",
            "work_items",
            "attempts",
            "artifacts",
            "run_events",
            "run_metadata",
        } <= tables
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
        assert [
            row[0]
            for row in connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
        ] == [1, 2]
        assert connection.execute("PRAGMA application_id").fetchone()[0] != 0

    assert store.get_run("01JTEST")["config"] == {"queries": ["lung"]}


def test_run_store_preserves_work_order_attempts_events_and_artifact_roles(tmp_path):
    store = AtlasRunStore(tmp_path / "atlas_run.sqlite3")
    store.create_run("run-1", "atlas-1", "1.0", {})
    later = store.add_work_item("run-1", "collection", "geo", "GSE2", 1)
    earlier = store.add_work_item("run-1", "collection", "geo", "GSE1", 0)

    assert [item["source_key"] for item in store.work_items("run-1", "collection")] == [
        "GSE1",
        "GSE2",
    ]

    first_attempt = store.record_attempt(
        earlier,
        outcome="retryable_error",
        retry_classification="transient",
        error_summary="timeout",
    )
    second_attempt = store.record_attempt(earlier, outcome="succeeded")
    assert first_attempt == 1
    assert second_attempt == 2
    assert [item["attempt_number"] for item in store.attempts(earlier)] == [1, 2]

    store.record_event("run-1", "work_retry", stage="collection", work_item_id=later)
    store.record_event("run-1", "work_complete", stage="collection", work_item_id=earlier)
    assert [event["sequence"] for event in store.events("run-1")] == [1, 2]

    store.register_artifact(
        "run-1", "final_atlas", "atlas.json", "application/json", "abc", 10
    )
    store.set_run_status("run-1", "complete")
    assert store.get_run("run-1")["status"] == "complete"
    assert store.artifact("run-1", "final_atlas")["relative_path"] == "atlas.json"
    assert [item["role"] for item in store.artifacts("run-1")] == ["final_atlas"]
    with pytest.raises(ValueError, match="artifact role already has a different path"):
        store.register_artifact(
            "run-1", "final_atlas", "snapshot.json", "application/json", "def", 12
        )


def test_run_store_allocates_event_sequences_across_concurrent_instances(tmp_path):
    path = tmp_path / "atlas_run.sqlite3"
    store = AtlasRunStore(path)
    store.create_run("run-1", "atlas-1", "1.0", {})
    workers = 12
    events_per_worker = 40
    barrier = threading.Barrier(workers)

    def record_events(worker: int) -> list[int]:
        local_store = AtlasRunStore(path)
        barrier.wait(timeout=5)
        return [
            local_store.record_event(
                "run-1",
                "concurrent_event",
                detail={"worker": worker, "index": index},
            )
            for index in range(events_per_worker)
        ]

    sequences = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(record_events, worker) for worker in range(workers)]
        for future in as_completed(futures):
            sequences.extend(future.result(timeout=10))

    expected = workers * events_per_worker
    assert sorted(sequences) == list(range(1, expected + 1))
    assert [event["sequence"] for event in store.events("run-1")] == list(
        range(1, expected + 1)
    )


def test_run_store_rejects_invalid_lifecycle_and_artifact_values(tmp_path):
    store = AtlasRunStore(tmp_path / "atlas_run.sqlite3")
    store.create_run("run-1", "atlas-1", "1.0", {})

    with pytest.raises(ValueError, match="unsupported run status"):
        store.set_run_status("run-1", "done")
    with pytest.raises(ValueError, match="relative path"):
        store.register_artifact(
            "run-1", "final_atlas", "/tmp/atlas.json", "application/json", "a", 1
        )


def test_run_store_rejects_legacy_checkpoint_database(tmp_path):
    path = tmp_path / "resume_state.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE checkpoint_meta(key TEXT PRIMARY KEY, value TEXT)")

    with pytest.raises(IncompatibleRunStoreError, match="legacy checkpoint"):
        AtlasRunStore(path)


def test_run_store_rejects_newer_or_foreign_versioned_databases(tmp_path):
    newer = tmp_path / "newer.sqlite3"
    with sqlite3.connect(newer) as connection:
        connection.execute("PRAGMA application_id=1096043603")
        connection.execute("PRAGMA user_version=99")
        connection.execute(
            "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY)"
        )
    with pytest.raises(IncompatibleRunStoreError, match="newer schema version"):
        AtlasRunStore(newer)

    foreign = tmp_path / "foreign.sqlite3"
    with sqlite3.connect(foreign) as connection:
        connection.execute("PRAGMA application_id=12345")
        connection.execute("PRAGMA user_version=1")
        connection.execute(
            "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY)"
        )
    with pytest.raises(IncompatibleRunStoreError, match="application id"):
        AtlasRunStore(foreign)


def test_interrupted_run_keeps_last_stage_and_early_receipts(tmp_path):
    from ThematicAtlases.runtime.trace import DevTraceWriter
    trace = DevTraceWriter(root=tmp_path, run_id="interrupted", manifest={"atlas_id":"test"})
    store = trace.checkpoint_store
    store.set_meta("pipeline_position", {"stage":"metadata", "state":"running", "early_review":False})
    store.put("thematic_review","direct:paper",0,"available",payload={"review":{"review_status":"completed"}})
    trace.manager.record_interruption()
    trace.manager.record_interruption()
    assert store.get_meta("pipeline_position")["state"] == "interrupted"
    assert trace.run_store.get_run(trace.directory.name)["status"] == "interrupted"
    with store._connection() as db:
        assert db.execute("select stage from run_events where event_type='run_interrupted'").fetchall()[0][0] == 'metadata'
        assert db.execute("select count(*) from run_events where event_type='run_interrupted'").fetchone()[0] == 1
        assert db.execute("select status from stage_state where stage='workflow'").fetchone()[0] == 'interrupted'
