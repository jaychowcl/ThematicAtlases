"""Review progress is durable per paper and the managed artifact is pre-filter."""
import json
from unittest.mock import Mock

import pytest

from ThematicAtlases.atlas import Atlas
from ThematicAtlases.checkpoint import CheckpointStore
from ThematicAtlases.filterer.filterer import AtlasFilterer
from ThematicAtlases.filterer.review import PublicationTextReviewer
from ThematicAtlases.runtime.trace import DevTraceWriter


class Collector:
    def __init__(self, refs=("2", "1", "3", "4")):
        self.refs = refs

    def collect_jsons(self, **kwargs):
        return [{
            "datalink_id": f"GSE{ref}",
            "publications": [{"pmid": ref, "text": f"sample {ref} é",
                              "text_source": "abstract", "full_text_status": "unavailable"}],
        } for ref in self.refs]


class Reviewer:
    def __init__(self):
        self.calls = []

    def review_relevancy(self, publication_text, accessions, **kwargs):
        self.calls.append(publication_text)
        if "3" in publication_text:
            raise TimeoutError("retry")
        if "4" in publication_text:
            raise ValueError("terminal")
        decision = "exclude" if accessions == ["GSE2"] else "uncertain"
        return {"strategy": "direct", "judgement": "not_relevant" if decision == "exclude" else "unsure",
                "reasoning": "sample evidence", "confidence": "high",
                "evidences": [], "criteria": [{"id": "condition", "description": "Sample has fibrosis"}],
                "accession_assessments": [{"accession": a, "decision": decision, "confidence": "high",
                                           "reason": "sample evidence",
                                           "exclusion_basis": "explicit_theme_mismatch" if decision == "exclude" else "none",
                                           "criteria": [{"criterion_id": "condition",
                                                         "status": "fails" if decision == "exclude" else "uncertain",
                                                         "evidence": {"source_kind": "publication_text", "source_id": a,
                                                                      "quote": publication_text}}]} for a in accessions],
                "accessions_to_remove": [{"accession": "GSE2", "reason": "sample evidence", "confidence": "high"}]
                if decision == "exclude" else []}


def collect(trace, filterer, reviewer, refs=("2","1","3","4")):
    atlas = Atlas(metadata={}, collector=Collector(refs), filterer=filterer)
    return atlas.collect_datasets(query=["fibrosis"], theme="fibrosis", reviewer=reviewer,
                                  review_filter="not_relevant", prune_accessions=True, _trace_writer=trace)


def test_checkpointed_atlas_keeps_full_receipts_out_of_review_and_restores_public_output(tmp_path, monkeypatch):
    from support.metadata_conversion import Converter, outcome
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.runtime import conversion_blocks as blocks

    trace = DevTraceWriter(str(tmp_path), "compact-review", {"debug_snapshots": False})
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1"), outcome("GSE2")))
    reviewer = Reviewer()
    full_read = blocks.read_conversion
    reads = []

    def observe_read(*args, **kwargs):
        reads.append(len(reviewer.calls))
        return full_read(*args, **kwargs)

    class Converted(Collector):
        def collect_jsons(self, *, checkpoint_store, **kwargs):
            return adapter.collect(super().collect_jsons(**kwargs), checkpoint_store)

    monkeypatch.setattr(blocks, "read_conversion", observe_read)
    atlas = Atlas(metadata={}, collector=Converted(("1", "2")), filterer=AtlasFilterer())
    result = atlas.collect_datasets(query=["fibrosis"], theme="fibrosis", reviewer=reviewer,
                                    review_filter="not_relevant", prune_accessions=True, _trace_writer=trace)
    assert reads == [2]
    assert [item["dataset_id"] for item in result["datasets"]] == ["GSE1"]
    assert "_atlas_conversion_reference" not in json.dumps(result)
    monkeypatch.setattr(blocks, "read_conversion", lambda *a, **kw: pytest.fail("export expanded diagnostics"))
    _, saved = export(trace, tmp_path / "snapshot.json")
    assert [record["datalink_id"] for record in saved["accessions"]] == ["GSE1", "GSE2"]
    assert all("diagnostics" in record["metadata_conversion"]["outcome"] for record in saved["accessions"])


def test_injected_filter_receives_complete_public_metadata(tmp_path):
    from support.metadata_conversion import Converter, outcome
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.runtime.conversion_records import reference_scope

    store = CheckpointStore(tmp_path / "state.sqlite")
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1")))
    with reference_scope(store):
        rows = adapter.collect([{"datalink_id": "GSE1"}], store)
    expected = adapter.collect([{"datalink_id": "GSE1"}], store)

    class CustomFilter:
        def filter_jsons(self, *, jsons, **options):
            assert jsons == expected
            return {"accessions": jsons}

    assert Atlas(metadata={}, filterer=CustomFilter())._filter_jsons(jsons=rows)["accessions"] == expected


def test_compatible_supplied_review_is_durable_and_reused(tmp_path):
    owner, reviewer = PublicationTextReviewer(), Reviewer()
    options = dict(contexts={"1": {"accessions": ["GSE1"]}}, theme="fibrosis", reviewer=reviewer)
    supplied = owner.review_publication_texts({"1": {"text": "one"}}, **options)
    store = CheckpointStore(tmp_path / "reviews.sqlite")
    assert owner.review_publication_texts(supplied, checkpoint_store=store, **options) == supplied
    row = store.get("thematic_review", "direct:1")
    assert row is not None
    assert row["status"] == "available"
    assert row["payload"]["review"] == supplied["1"]["agentic_curator"]
    assert row["payload"]["input_hash"] == supplied["1"]["agentic_curator"]["review_input_hash"]
    assert store.get("publication_text", row["payload"]["text_ref"]["key"])
    assert owner.review_publication_texts({"1": {"text": "one"}}, checkpoint_store=store, **options) == supplied
    assert len(reviewer.calls) == 1
    assert store.get("thematic_review", "direct:1") == row


@pytest.mark.parametrize("debug", [True, False])
def test_collection_writes_only_at_the_pre_filter_boundary(tmp_path, monkeypatch, debug):
    trace = DevTraceWriter(str(tmp_path), "run", {"debug_snapshots": debug})
    filterer, reviewer = AtlasFilterer(), Reviewer()
    attach = Mock(wraps=filterer.accessions_with_publication_text_refs)
    monkeypatch.setattr(filterer, "accessions_with_publication_text_refs", attach)
    write = Mock(wraps=trace.write)
    monkeypatch.setattr(trace, "write", write)
    collect(trace, filterer, reviewer)
    writes = [c for c in write.call_args_list if c.args[0] == "resume_review_progress.json"]
    assert (len(writes), attach.call_count) == (int(debug), 1)
    if debug:
        payload = json.loads((trace.directory / "resume_review_progress.json").read_text())
        assert list(payload["publication_texts"]) == ["2", "1", "3", "4"]
        assert [r["datalink_id"] for r in payload["accessions"]] == ["GSE2", "GSE1", "GSE3", "GSE4"]
    assert len(trace.checkpoint_store.items("thematic_review")) == 4


def export(trace, destination):
    from ThematicAtlases.runtime.review_snapshot import export_review_snapshot
    report = export_review_snapshot(trace.directory.parent, trace.directory.name, destination)
    return report, json.loads(destination.read_bytes())


@pytest.mark.parametrize("debug", [True, False])
def test_on_demand_matches_pre_filter_evidence_and_failure_dispositions(tmp_path, debug):
    trace = DevTraceWriter(str(tmp_path), "run", {"debug_snapshots": debug})
    native = collect(trace, AtlasFilterer(), Reviewer())
    report, data = export(trace, tmp_path / "export.json")
    assert (report["state"], report["expected_papers"], report["recorded_papers"]) == ("finished", 4, 4)
    assert list(data["publication_texts"]) == ["2", "1", "3", "4"]
    assert [r["publications"][0]["publication_text_ref"] for r in data["accessions"]] == ["2", "1", "3", "4"]
    assert "GSE2" not in {r["dataset_id"] for r in native["datasets"]}
    for ref, disposition in (("2", "exclude"), ("1", "uncertain")):
        p = data["publication_texts"][ref]
        c = p["agentic_curator"]["accession_assessments"][0]
        assert c["decision"] == disposition
        assert c["criteria"][0]["evidence"]["quote"] == p["text"]
    for ref, category in (("3", "retryable"), ("4", "terminal")):
        p = data["publication_texts"][ref]
        assert p["agentic_curator"]["error"]["retry_category"] == category
        assert p["text"] == f"sample {ref} é"
    managed = trace.directory / "resume_review_progress.json"
    if debug:
        assert data == json.loads(managed.read_bytes())
    else:
        assert not managed.exists()


def test_empty_roster_is_distinct_from_review_not_started(tmp_path):
    trace = DevTraceWriter(str(tmp_path), "run", {})
    dest = tmp_path / "export.json"
    before, empty = export(trace, dest)
    collect(trace, AtlasFilterer(), Reviewer(), refs=())
    after, finished = export(trace, dest)
    assert finished == empty == {"accessions": [], "publication_texts": {}}
    assert (before["state"], before["expected_papers"], before["recorded_papers"]) == ("not_started", None, 0)
    assert (after["state"], after["expected_papers"], after["recorded_papers"]) == ("finished", 0, 0)


def test_interrupted_after_commit_then_resume_matches_uninterrupted(tmp_path, monkeypatch):
    trace = DevTraceWriter(str(tmp_path), "resume", {"debug_snapshots": True})
    reviewer = Reviewer()
    options = dict(filterer=AtlasFilterer(), reviewer=reviewer, refs=("2", "1"))
    store = trace.checkpoint_store
    put = store.put
    def interrupt(stage, *args, **kwargs):
        put(stage, *args, **kwargs)
        if stage == "thematic_review":
            raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(store, "put", interrupt)
        with pytest.raises(KeyboardInterrupt):
            collect(trace, **options)
    report, data = export(trace, tmp_path / "partial.json")
    assert (report["state"], report["expected_papers"], report["recorded_papers"]) == ("partial", 2, 1)
    assert list(data["publication_texts"]) == ["2"]
    assert not (trace.directory / "resume_review_progress.json").exists()
    collect(DevTraceWriter.existing(trace.directory), **options)
    assert reviewer.calls == ["sample 2 é", "sample 1 é"]
    normal = DevTraceWriter(str(tmp_path), "normal", {"debug_snapshots": True})
    collect(normal, AtlasFilterer(), Reviewer(), refs=("2", "1"))
    assert export(trace, tmp_path / "completed.json")[1] == export(normal, tmp_path / "control.json")[1]
    assert json.loads((trace.directory / "resume_review_progress.json").read_bytes()) == export(trace, tmp_path / "check.json")[1]


def test_snapshot_failure_preserves_prior_file_and_committed_reviews(tmp_path, monkeypatch):
    import os
    trace = DevTraceWriter(str(tmp_path), "run", {"debug_snapshots": True})
    managed = trace.directory / "resume_review_progress.json"
    managed.write_text('{"prior": true}')
    reviewer = Reviewer()
    replace = os.replace
    def fail(src, dst):
        if dst == managed:
            raise OSError("simulated publication failure")
        replace(src, dst)
    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="simulated"):
            collect(trace, AtlasFilterer(), reviewer, refs=("1",))
    assert json.loads(managed.read_bytes()) == {"prior": True}
    report, intended = export(trace, tmp_path / "recovered.json")
    assert report["recorded_papers"] == 1
    collect(trace, AtlasFilterer(), reviewer, refs=("1",))
    assert reviewer.calls == ["sample 1 é"]
    assert intended == json.loads(managed.read_bytes())


def test_concurrent_export_reads_one_sqlite_snapshot(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from ThematicAtlases.runtime import review_snapshot

    trace = DevTraceWriter(str(tmp_path), "run", {})
    first, read, finished = Event(), Event(), Event()
    reviewer = Reviewer()
    put = trace.checkpoint_store.put
    def put_one(stage, key, *args, **kwargs):
        put(stage, key, *args, **kwargs)
        if stage == "thematic_review" and key == "direct:2":
            first.set()
            assert read.wait(10)
    get = review_snapshot._CheckpointReader.get
    def read_one(self, stage, key):
        if stage == "thematic_review" and key == "direct:2":
            read.set()
            assert finished.wait(10)
        return get(self, stage, key)
    monkeypatch.setattr(trace.checkpoint_store, "put", put_one)
    monkeypatch.setattr(review_snapshot._CheckpointReader, "get", read_one)
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(collect, trace, AtlasFilterer(), reviewer, ("2","1"))
        writer.add_done_callback(lambda _: finished.set())
        assert first.wait(10)
        report, data = export(trace, tmp_path / "during.json")
        writer.result()
    assert (report["state"], report["recorded_papers"]) == ("partial", 1)
    assert list(data["publication_texts"]) == ["2"]
    assert export(trace, tmp_path / "after.json")[0]["recorded_papers"] == 2


def test_historical_managed_destinations_and_broken_evidence_fail_closed(tmp_path):
    trace = DevTraceWriter(str(tmp_path), "run", {"atlas_out": str(tmp_path / "atlas.json")})
    for name in (trace.directory / "atlas_run.sqlite3", trace.directory / "resume_review_progress.json",
                 tmp_path / "atlas.json", tmp_path / "atlas.summary.json"):
        with pytest.raises(ValueError, match="managed"):
            export(trace, name)
    collect(trace, AtlasFilterer(), Reviewer(), refs=("1",))
    dest = tmp_path / "export.json"
    export(trace, dest)
    original = dest.read_bytes()
    store = trace.checkpoint_store
    row = store.get("publication_text", "ref:1")
    row["payload"]["publication"]["text"] = "changed"
    store.put("publication_text", "ref:1", 0, "available", payload=row["payload"])
    with pytest.raises(ValueError, match="source evidence"):
        export(trace, dest)
    manifest = trace.directory / "00_run_manifest.json"
    values = json.loads(manifest.read_bytes())
    del values["review_snapshot_format"]
    manifest.write_text(json.dumps(values))
    with pytest.raises(ValueError, match="Unsupported review snapshot format"):
        export(trace, dest)
    assert dest.read_bytes() == original


@pytest.mark.parametrize("ref,status", [("3","retryable_error"), ("4","terminal_error")])
def test_supplied_failed_review_preserves_retry_disposition(tmp_path, ref, status):
    owner, reviewer = PublicationTextReviewer(), Reviewer()
    options = dict(contexts={ref: {"accessions": ["GSE"+ref]}}, theme="fibrosis", reviewer=reviewer)
    supplied = owner.review_publication_texts({ref: {"text": ref}}, **options)
    store = CheckpointStore(tmp_path / "reviews.sqlite")
    assert owner.review_publication_texts(supplied, checkpoint_store=store, **options) == supplied
    row = store.get("thematic_review", "direct:"+ref)
    assert row["status"] == status
    assert row["error_type"] == supplied[ref]["agentic_curator"]["error_type"]
    owner.review_publication_texts(supplied, checkpoint_store=store, **options)
    assert len(reviewer.calls) == (2 if ref == "3" else 1)


def test_forwarding_filter_keeps_current_format_and_one_managed_write(tmp_path, monkeypatch):
    class ForwardingFilter(AtlasFilterer):
        def filter_jsons(self, _review_progress_callback=None, **kwargs):
            return super().filter_jsons(_review_progress_callback=_review_progress_callback, **kwargs)

    trace = DevTraceWriter(str(tmp_path), "run", {"debug_snapshots": True})
    write = Mock(wraps=trace.write)
    monkeypatch.setattr(trace, "write", write)
    collect(trace, ForwardingFilter(), Reviewer(), refs=("2", "1"))
    assert len([call for call in write.call_args_list if call.args[0] == "resume_review_progress.json"]) == 1
    assert export(trace, tmp_path / "output.json")[0]["recorded_papers"] == 2


def test_changed_context_does_not_export_an_earlier_decision(tmp_path):
    trace = DevTraceWriter(str(tmp_path), "run", {"debug_snapshots": False})
    reviewer = Reviewer()
    collect(trace, AtlasFilterer(), reviewer, refs=("1",))
    class Interrupted(Reviewer):
        def review_relevancy(self, **kwargs):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        collect(trace, AtlasFilterer(), Interrupted(), refs=("1",))
    report, data = export(trace, tmp_path / "changed.json")
    assert (report["state"], report["expected_papers"], report["recorded_papers"]) == ("partial", 1, 0)
    assert data["publication_texts"] == {}
