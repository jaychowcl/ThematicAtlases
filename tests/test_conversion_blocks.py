"""Oversized conversions retain the complete logical v2 payload under a low SQLite ceiling."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import pytest

from ThematicAtlases.runtime.checkpoint import CheckpointStore

STAGE = "metadata_conversion"
KEY = "geo:GSE100911"
MIB = 1024 ** 2


class LimitedStore(CheckpointStore):
    def _connect(self):
        db = super()._connect()
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * MIB)
        return db


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).digest()


def fixture():
    first = {"code": "curation", "message": "λ" * 1024}
    other = {"code": "source_only", "message": "source evidence"}
    history = [{"stage": "source", "diagnostics": [other, first, other]},
               {"stage": "msc.conversion", "diagnostics": [first] * 900}]
    return {"attempt_id": "previous", "packages": [{"series": {"iid": "GSE100911"}}],
            "outcome": {"diagnostics": [first] * 900, "dataset_outcomes": {
                "GSE100911": {"history": history}, "GSE2": {"history": [{"diagnostics": []}]}}}}


def test_oversize_ordered_warnings_round_trip_after_reopen(tmp_path):
    store = LimitedStore(tmp_path / "checkpoints.sqlite")
    payload = fixture()
    store.put(STAGE, KEY, 0, "available", payload=payload)
    restored = LimitedStore(store.path).get(STAGE, KEY)["payload"]
    assert checksum(restored) == checksum(payload)
    with sqlite3.connect(store.path) as db:
        marker = db.execute("select payload from checkpoint_items").fetchone()[0]
        assert len(marker) < 4096
        assert db.execute("select max(length(data)) from checkpoint_blocks").fetchone()[0] <= 4 * MIB


@pytest.mark.skipif(not os.getenv("TA_REAL_CHECKPOINT"), reason="requires saved fibrosis checkpoint")
def test_real_gse100911_under_reduced_limit(tmp_path):
    uri = Path(os.environ["TA_REAL_CHECKPOINT"]).resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as source:
        raw, = source.execute("select payload from checkpoint_items where stage=? and item_key=?",
                              (STAGE, KEY)).fetchone()
    assert len(raw.encode()) == 17_281_115
    store = LimitedStore(tmp_path / "real.sqlite")
    store.put(STAGE, KEY, 0, "available", payload=json.loads(raw))
    assert checksum(LimitedStore(store.path).get(STAGE, KEY)["payload"]) == hashlib.sha256(raw.encode()).digest()


def test_review_overlay_under_limit_and_replaced_attempt(tmp_path, monkeypatch):
    from random import Random
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.runtime.review_snapshot import ReviewSnapshot, export_review_snapshot
    from ThematicAtlases.runtime.trace import DevTraceWriter
    from support.metadata_conversion import Converter, outcome

    trace = DevTraceWriter(str(tmp_path), "trace", {})
    store = trace.checkpoint_store
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1")))
    records = adapter.collect([{"datalink_id": "GSE1"}], store)
    records[0]["review_specific"] = Random(3201).randbytes(9 * MIB).hex()
    original = sqlite3.connect

    def limited(*args, **kwargs):
        db = original(*args, **kwargs)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * MIB)
        return db

    monkeypatch.setattr(sqlite3, "connect", limited)
    snapshot = ReviewSnapshot(trace)
    with snapshot.roster({}, str) as observe:
        assert list(observe(records)) == records
    store.put(STAGE, "geo:GSE1", 0, "no_data", payload={"packages": []})
    destination = tmp_path / "export.json"
    export_review_snapshot(tmp_path, "trace", destination)
    assert json.loads(destination.read_bytes()) == {"accessions": records, "publication_texts": {}}
    with original(store.path) as db:
        assert db.execute("select max(length(record)) from review_accessions").fetchone()[0] < 128


def test_refs_cross_blocks_and_pool_preserves_dataset_only_warning(tmp_path, monkeypatch):
    import struct
    from ThematicAtlases.runtime import conversion_blocks as blocks
    monkeypatch.setattr(blocks, "BLOCK_SIZE", 4096)
    store = LimitedStore(tmp_path / "state.sqlite")
    payload = fixture()
    store.put(STAGE, KEY, 0, "available", payload=payload)
    with sqlite3.connect(store.path) as db:
        attempt = json.loads(db.execute("select payload from checkpoint_items").fetchone()[0])["attempt"]
        warnings = b"".join(blocks.read_blocks(db, attempt, "warnings")).splitlines()
        assert [json.loads(value)["code"] for value in warnings] == ["curation", "source_only"]
        refs = list(blocks.read_blocks(db, attempt, "refs/0"))
        assert len(refs) > 1
        assert list(struct.iter_unpack(">Q", b"".join(refs))) == [(0,)] * 900
    assert store.get(STAGE, KEY)["payload"] == payload


@pytest.mark.parametrize("replacement", [False, True])
def test_interrupted_write_leaves_previous_status_and_history_intact(tmp_path, replacement):
    store = LimitedStore(tmp_path / "state.sqlite")
    if replacement:
        store.put(STAGE, KEY, 1, "no_data", payload={"packages": []})
    with sqlite3.connect(store.path) as db:
        before = db.execute("select count(*) from checkpoint_streams").fetchone()
        db.execute("""create trigger abort_block before insert on checkpoint_blocks when new.number=1
                      begin select raise(ABORT, 'simulated interruption'); end""")
    with pytest.raises(RuntimeError, match=KEY):
        store.put(STAGE, KEY, 2, "available", payload={"packages": ["x" * (5 * MIB)]})
    with sqlite3.connect(store.path) as db:
        assert db.execute("select count(*) from checkpoint_streams").fetchone() == before
        assert db.execute("select count(*) from checkpoint_attempt_history").fetchone() == (0,)
    row = store.get(STAGE, KEY)
    assert (row["status"], row["payload"]) == ("no_data", {"packages": []}) if replacement else row is None


@pytest.mark.parametrize("change", ["delete from checkpoint_blocks where stream='package/0'",
                                    "update checkpoint_blocks set sha256=zeroblob(32) where stream='warnings'"])
def test_corruption_fails_full_read_but_status_uses_summary(tmp_path, change):
    store = LimitedStore(tmp_path / "state.sqlite")
    store.put(STAGE, KEY, 0, "available", payload=fixture())
    with sqlite3.connect(store.path) as db:
        db.execute(change)
    assert store.get(STAGE, KEY, summary=True)["package_count"] == 1
    assert store.retry_report()["requires_retry"] is False
    with pytest.raises(ValueError, match="checkpoint blocks"):
        store.get(STAGE, KEY)


@pytest.mark.skipif(not os.getenv("TA_LARGE_CHECKPOINT"), reason="explicit multi-GiB scale test")
def test_single_logical_stream_above_two_gib(tmp_path):
    from ThematicAtlases.runtime.conversion_blocks import read_blocks
    store = LimitedStore(tmp_path / "large.sqlite")
    text = "x" * (4 * MIB)
    store.put(STAGE, KEY, 0, "available", payload={"packages": [[text] * 513]})
    expected = hashlib.sha256()
    expected.update(b"[")
    for i in range(513):
        expected.update((b',"' if i else b'"') + text.encode() + b'"')
    expected.update(b"]")
    actual = hashlib.sha256()
    with sqlite3.connect(store.path) as db:
        attempt, size, count = db.execute("select attempt,size,blocks from checkpoint_streams where stream='package/0'").fetchone()
        assert size > 2 ** 31
        assert count == (size + 4 * MIB - 1) // (4 * MIB)
        assert db.execute("select max(length(data)) from checkpoint_blocks").fetchone()[0] <= 4 * MIB
        for block in read_blocks(db, attempt, "package/0"):
            actual.update(block)
    assert actual.digest() == expected.digest()


def test_legacy_inline_replacement_history_and_review_reference(tmp_path):
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.runtime.review_snapshot import ReviewSnapshot, export_review_snapshot
    from ThematicAtlases.runtime.trace import DevTraceWriter
    from support.metadata_conversion import Converter, outcome
    trace = DevTraceWriter(str(tmp_path), "mixed", {})
    store = trace.checkpoint_store
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1")))
    record = {"datalink_id": "GSE1"}
    legacy_record = adapter.collect([record])[0]
    legacy = json.loads(json.dumps({**legacy_record["metadata_conversion"],
                                    "packages": [legacy_record["accession_metadata"]]}))
    manifest_file = trace.directory / "00_run_manifest.json"
    manifest = json.loads(manifest_file.read_text())
    manifest_file.write_text(json.dumps({**manifest, "workflow_checkpoint_contract": "2.0"}))
    with sqlite3.connect(store.path) as db:
        db.execute("insert into checkpoint_items(stage,item_key,ordinal,status,payload) values(?,?,?,?,?)",
                   (STAGE, "geo:GSE1", 0, "available", json.dumps(legacy)))
    trace = DevTraceWriter.existing(trace.directory)
    store = trace.checkpoint_store
    rows = adapter.collect([record], store, cached_only=True)
    rows[0]["metadata_conversion"]["annotation"] = "snapshot edit"
    with ReviewSnapshot(trace).roster({}, str) as observe:
        assert list(observe(rows)) == rows
    assert json.loads(manifest_file.read_text())["workflow_checkpoint_contract"] == "2.1"
    store.put(STAGE, "geo:GSE1", 0, "available", payload={"packages": ["replacement"]})
    assert store.history(STAGE, "geo:GSE1")[0]["payload"] == legacy
    output = tmp_path / "old.json"
    export_review_snapshot(tmp_path, "mixed", output)
    assert json.loads(output.read_bytes())["accessions"] == rows
    with sqlite3.connect(store.path) as db:
        assert db.execute("select count(*) from checkpoint_streams where attempt like 'inline-%' and stream='layout'").fetchone() == (1,)


def test_normalized_projection_and_archived_attempt_are_readable(tmp_path):
    from ThematicAtlases.runtime import conversion_blocks as blocks
    from ThematicAtlases.runtime.trace import DevTraceWriter
    trace = DevTraceWriter(str(tmp_path), "ledger", {})
    store = trace.checkpoint_store
    store.put(STAGE, KEY, 0, "available", payload=fixture())
    store.put(STAGE, KEY, 0, "available", payload={"packages": ["next"]})
    row, = trace.run_store.work_items("ledger", STAGE)
    assert json.loads(row["payload_json"]) == {"packages": ["next"]}
    prior, = trace.run_store.attempts(row["work_item_id"])
    assert json.loads(prior["payload_json"]) == fixture()
    archive = tmp_path / "archive.sqlite"
    store.archive_items(STAGE, [KEY], archive, archive_id="conversion")
    with sqlite3.connect(archive) as db:
        marker = json.loads(db.execute("select payload from checkpoint_archive_items").fetchone()[0])
        assert blocks.read_conversion(db, marker["attempt"]) == {"packages": ["next"]}


def test_oversized_scalar_and_incompressible_boundary(tmp_path):
    from random import Random
    from ThematicAtlases.runtime import conversion_blocks as blocks
    store = LimitedStore(tmp_path / "scalar.sqlite")
    warning = {"message": ("\\\n雪" * 850000) + "tail"}
    payload = {"packages": [], "outcome": {"diagnostics": [warning, warning]}}
    store.put(STAGE, KEY, 0, "available", payload=payload)
    assert store.get(STAGE, KEY)["payload"] == payload
    raw = Random(42).randbytes(blocks.BLOCK_SIZE)
    with sqlite3.connect(store.path) as db:
        writer = blocks.BlockWriter(db, "raw-test", "raw")
        writer.write(raw)
        writer.finish()
        assert db.execute("select codec,length(data) from checkpoint_blocks where attempt='raw-test'").fetchone() == ("raw", 4194304)
        assert list(blocks.read_blocks(db, "raw-test", "raw")) == [raw]


def test_large_error_value_uses_attempt_blocks(tmp_path):
    store = LimitedStore(tmp_path / "failed.sqlite")
    error = "failed" * (2 * MIB)
    store.put(STAGE, KEY, 0, "terminal_error", payload={"packages": []}, error=error)
    assert store.get(STAGE, KEY)["error"] == error
    with sqlite3.connect(store.path) as db:
        assert db.execute("select length(error) from checkpoint_items").fetchone()[0] < 128


def test_reconstructed_warning_occurrences_can_be_edited_independently(tmp_path):
    store = LimitedStore(tmp_path / "independent.sqlite")
    store.put(STAGE, KEY, 0, "available", payload=fixture())
    outcome = store.get(STAGE, KEY)["payload"]["outcome"]
    outcome["diagnostics"][0]["code"] = "reviewer's edit"
    assert outcome["diagnostics"][1]["code"] == "curation"
    assert outcome["dataset_outcomes"]["GSE100911"]["history"][0]["diagnostics"][1]["code"] == "curation"
