"""Whole-study conversions are the only metadata recovery boundary."""
import pytest
from meta_standards_converter.converters.unified.contracts import ConversionBatchResult, ConversionItemResult
from meta_standards_converter.runtime_contracts import SafeErrorEnvelope, RetryCategory
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.integrations.conversion import MetadataConversionAdapter

from support.metadata_conversion import Converter, outcome


@pytest.mark.parametrize("repository,accession", [("geo", "GSE1"), ("arrayexpress", "E-MTAB-1")])
def test_completed_conversion_reused_with_all_packages_and_current_provenance(tmp_path, repository, accession):
    store = CheckpointStore(tmp_path / "checkpoint.sqlite")
    converter = Converter(outcome(accession, "GSE2"))
    adapter = MetadataConversionAdapter(repository, converter=converter)
    record = {"datalink_id": accession, "publications": [{"pmid": "1"}]}
    first = adapter.collect([record], store)
    again = adapter.collect([{**record, "publications": [{"pmid": "2"}]}], store)
    assert len(first) == len(again) == 2
    assert all(r["publications"] == [{"pmid": "2"}] for r in again)
    assert len(converter.calls) == 1
    assert converter.calls[0][1]["preparation"].enrichment == "standard"
    assert converter.calls[0][1]["preparation"].expand_studies is True
    assert set(store.stage_status_counts()) == {"metadata_conversion"}


def test_partial_is_reused_and_failed_explicit_retry_retains_valid_payload(tmp_path):
    store = CheckpointStore(tmp_path / "checkpoint.sqlite")
    failure = ConversionBatchResult([ConversionItemResult("input_1", "GSE1", error=SafeErrorEnvelope(
        "Timeout", retry_category=RetryCategory.RETRYABLE))])
    converter = Converter(outcome("GSE1", partial=True), failure)
    adapter = MetadataConversionAdapter("geo", converter=converter)
    record = {"datalink_id": "GSE1", "publications": []}
    assert adapter.collect([record], store)[0]["metadata_status"] == "partial"
    adapter.collect([record], store)
    assert len(converter.calls) == 1
    store.request_retries(items={"metadata_conversion": ["geo:GSE1"]})
    result = adapter.collect([record], store)[0]
    assert result["metadata_status"] == "partial"
    assert result["accession_metadata"]["series"]["iid"] == "GSE1"
    assert store.get("metadata_conversion", "geo:GSE1")["status"] == "retryable_error"


def test_interrupted_conversion_repeats_only_unfinished_study(tmp_path):
    store = CheckpointStore(tmp_path / "checkpoint.sqlite")
    converter = Converter(outcome("GSE1"), KeyboardInterrupt(), outcome("GSE2"))
    adapter = MetadataConversionAdapter("geo", converter=converter)
    records = [{"datalink_id": a} for a in ("GSE1", "GSE2")]
    with pytest.raises(KeyboardInterrupt):
        adapter.collect(records, store)
    assert len(adapter.collect(records, store)) == 2
    assert [call[0] for call in converter.calls] == ["GSE1", "GSE2", "GSE2"]


def test_invalid_result_never_becomes_no_data(tmp_path):
    store = CheckpointStore(tmp_path / "checkpoint.sqlite")
    failed = ConversionBatchResult([ConversionItemResult("input_1", "GSE1", validation="invalid")])
    result = MetadataConversionAdapter("geo", converter=Converter(failed)).collect([{"datalink_id": "GSE1"}], store)
    assert result[0]["metadata_status"] == "error"
    assert store.get("metadata_conversion", "geo:GSE1")["status"] == "terminal_error"


def test_failed_retry_of_partial_does_not_automatically_repeat(tmp_path):
    store=CheckpointStore(tmp_path/'state.sqlite')
    converter=Converter(outcome('GSE1',partial=True),TimeoutError('wait'))
    adapter=MetadataConversionAdapter('geo',converter=converter)
    record={'datalink_id':'GSE1'}
    adapter.collect([record],store)
    store.request_retries(items={'metadata_conversion':['geo:GSE1']})
    adapter.collect([record],store)
    assert adapter.collect([record],store)[0]['metadata_status']=='partial'
    assert len(converter.calls)==2


def test_incomplete_empty_conversion_is_not_no_data(tmp_path):
    store=CheckpointStore(tmp_path/'state.sqlite')
    result=MetadataConversionAdapter('geo',converter=Converter(outcome(partial=True))).collect([{'datalink_id':'GSE1'}],store)
    assert result[0]['metadata_status']=='error'


def test_failed_conversion_with_valid_partial_payload_retains_data_and_failure(tmp_path):
    partial = outcome('GSE1', partial=True)
    partial.items[0].execution = 'failed'
    partial.items[0].error = SafeErrorEnvelope('OptionalProviderTimeout', retry_category=RetryCategory.RETRYABLE)
    store = CheckpointStore(tmp_path/'state.sqlite')
    result = MetadataConversionAdapter('geo', converter=Converter(partial)).collect([{'datalink_id': 'GSE1'}], store)
    assert result[0]['metadata_status'] == 'partial'
    assert result[0]['accession_metadata']['series']['iid'] == 'GSE1'
    assert store.get('metadata_conversion', 'geo:GSE1')['status'] == 'retryable_error'
    assert result[0]['metadata_conversion']['last_failure']['error']['error_type'] == 'OptionalProviderTimeout'


def test_collector_rejects_retired_tags_even_without_geo_handler():
    from ThematicAtlases.collector import AtlasCollector
    with pytest.raises(ValueError,match='metadata_conversion'):
        AtlasCollector(metadata_handlers={}).collect_accession_metadata([],retry_tags={})


def test_transport_outcome_persists_error_identity_and_cooldown(tmp_path):
    import time
    retry_at = time.time() + 60
    failure = ConversionBatchResult([ConversionItemResult('input_1', 'GSE1', retry_at=retry_at,
        error=SafeErrorEnvelope('ProviderCooldown', retry_category=RetryCategory.RETRYABLE))])
    converter = Converter(failure)
    store = CheckpointStore(tmp_path/'state.sqlite')
    adapter = MetadataConversionAdapter('geo', converter=converter)
    adapter.collect([{'datalink_id':'GSE1'}], store)
    saved = store.get('metadata_conversion', 'geo:GSE1')
    assert saved['error_type'] == 'ProviderCooldown'
    assert saved['failure_category'] == 'transient'
    assert saved['payload']['next_retry_at'] == retry_at
    adapter.collect([{'datalink_id':'GSE1'}], store)
    assert len(converter.calls) == 1


def test_related_packages_keep_their_repository_and_originating_publications():
    from ThematicAtlases.harmonizer import AtlasHarmonizer
    record = {'datalink_id':'E-MTAB-1', 'accession_repository':'arrayexpress', 'publications':[{'pmid':'1'}]}
    result = MetadataConversionAdapter('arrayexpress', converter=Converter(outcome('E-MTAB-1','GSE2'))).collect([record])
    assert [r['metadata_repository'] for r in result] == ['arrayexpress','geo']
    assert [r['accession_repository'] for r in result] == ['arrayexpress','geo']
    assert all(r['publications'] == record['publications'] for r in result)
    assert all(AtlasHarmonizer()._eligibility_reason(r) is None for r in result)
    assert result[1]['source_datalink_id'] == 'E-MTAB-1'


def test_scoped_collection_keeps_checkpoint_references_until_materialization(tmp_path, monkeypatch):
    from ThematicAtlases.runtime import conversion_blocks as blocks
    from ThematicAtlases.runtime.conversion_records import reference_scope, materialize_record

    store = CheckpointStore(tmp_path / "checkpoint.sqlite")
    converter = Converter(outcome("GSE1", "GSE2"), outcome("GSE3"))
    adapter = MetadataConversionAdapter("geo", converter=converter)
    inputs = [{"datalink_id": key, "publications": [{"pmid": "7"}]} for key in ("GSE1", "GSE3")]
    full_read = blocks.read_conversion
    reads = []

    def observed(*args, **kwargs):
        reads.append(args[1])
        return full_read(*args, **kwargs)

    monkeypatch.setattr(blocks, "read_conversion", observed)
    with reference_scope(store):
        first = adapter.collect(inputs, store)
        again = adapter.collect(inputs, store)
    assert [record["datalink_id"] for record in first] == ["GSE1", "GSE2", "GSE3"]
    assert len(converter.calls) == 2
    assert reads == []
    expected = adapter.collect(inputs, store)
    assert [materialize_record(r) for r in first] == expected
    assert [materialize_record(r) for r in again] == expected


@pytest.mark.parametrize("layout", ["inline", "previous_blocks", "indexed"])
def test_original_attempt_survives_replacement_and_review_export(tmp_path, layout, monkeypatch):
    import json
    import sqlite3
    from ThematicAtlases.runtime import conversion_blocks as blocks
    from ThematicAtlases.runtime.conversion_records import materialize_record, reference_scope
    from ThematicAtlases.runtime.review_snapshot import ReviewSnapshot, _roster_record
    from ThematicAtlases.runtime.trace import DevTraceWriter

    trace = DevTraceWriter(str(tmp_path), "original", {"debug_snapshots": True})
    store = trace.checkpoint_store
    key = "geo:GSE1"
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1", "GSE2")))
    inputs = [{"datalink_id": "GSE1", "publications": [{"pmid": "1"}]}]
    original = adapter.collect(inputs, store)
    payload = store.get("metadata_conversion", key)["payload"]
    if layout == "inline":
        # Include the original v2 inline format without an attempt UUID.
        payload.pop("attempt_id", None)
        with sqlite3.connect(store.path) as db:
            db.execute("UPDATE checkpoint_items SET payload=? WHERE stage='metadata_conversion' AND item_key=?",
                       (json.dumps(payload), key))
    elif layout == "previous_blocks":
        store.put("metadata_conversion", key, 0, "available", payload=payload)
    original = adapter.collect(inputs, store)
    with reference_scope(store):
        refs = adapter.collect(inputs, store)
    # The reader and snapshot must use the same immutable attempt after a retry.
    store.put("metadata_conversion", key, 0, "terminal_error", payload={"packages": []})
    assert [materialize_record(row) for row in refs] == original
    snapshot = ReviewSnapshot(trace)
    with monkeypatch.context() as patch:
        patch.setattr(blocks, "read_conversion", lambda *a, **kw: pytest.fail("roster expanded diagnostics"))
        with snapshot.roster({}, str) as observe:
            assert list(observe(refs)) == refs
    with sqlite3.connect(store.path) as db:
        replay = [_roster_record(db, *row) for row in db.execute("SELECT ordinal,record FROM review_accessions ORDER BY ordinal")]
    assert replay == original
    trace.write("01_collected_accessions.json", refs)
    assert json.loads((trace.directory / "01_collected_accessions.json").read_text()) == original


def test_related_packages_keep_evidence_through_alias_merge_and_review(tmp_path, monkeypatch):
    from ThematicAtlases.collector import AtlasCollector
    from ThematicAtlases.filterer.review import PublicationTextReviewer
    from ThematicAtlases.runtime import conversion_blocks as blocks
    from ThematicAtlases.runtime.conversion_records import materialize_record, reference_scope
    from ThematicAtlases.wrappers.metadata_records import merge_metadata_evidence

    first, second = outcome("GSE1", "GSE2"), outcome("GSE2")
    second.items[0].payload[0]["series"]["title"] = "distinct original study metadata"
    store = CheckpointStore(tmp_path / "state.sqlite")
    adapter = MetadataConversionAdapter("geo", converter=Converter(first, second))
    inputs = [{"datalink_id": key, "publications": [{"pmid": key, "publication_text_ref": key}]}
              for key in ("GSE1", "GSE2")]
    full = adapter.collect(inputs, store)
    expected = merge_metadata_evidence(full[1], full[2])
    expected_context = PublicationTextReviewer().publication_review_contexts(full)
    with reference_scope(store), monkeypatch.context() as patch:
        patch.setattr(blocks, "read_conversion", lambda *a, **kw: pytest.fail("early full read"))
        refs = adapter.collect(inputs, store, cached_only=True)
        merged = merge_metadata_evidence(refs[1], refs[2])
        assert AtlasCollector._metadata_aliases(merged) == AtlasCollector._metadata_aliases(expected)
        assert PublicationTextReviewer().publication_review_contexts(refs) == expected_context
    assert materialize_record(merged) == expected
    assert len(merged["metadata_alternatives"]) == 1


def test_debug_output_visits_diagnostic_occurrences_without_expanding_the_receipt(tmp_path, monkeypatch):
    import json
    from ThematicAtlases.runtime import conversion_blocks as blocks
    from ThematicAtlases.runtime.conversion_records import reference_scope
    from ThematicAtlases.runtime.trace import DevTraceWriter

    trace = DevTraceWriter(str(tmp_path), "export", {"debug_snapshots": True})
    store = trace.checkpoint_store
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1")))
    inputs = [{"datalink_id": "GSE1"}]
    adapter.collect(inputs, store)
    payload = store.get("metadata_conversion", "geo:GSE1")["payload"]
    warnings = [{"z": "repeated", "a": [3]}, {"a": "é"}, {"z": "repeated", "a": [3]}]
    payload["outcome"].update(diagnostics=warnings, dataset_outcomes={
        "GSE1": {"history": [{"diagnostics": list(reversed(warnings))}, {"diagnostics": []}]}
    })
    store.put("metadata_conversion", "geo:GSE1", 0, "available", payload=payload)
    expected = adapter.collect(inputs, store)
    with reference_scope(store):
        compact = adapter.collect(inputs, store)
    monkeypatch.setattr(blocks, "read_conversion", lambda *a, **kw: pytest.fail("debug writer expanded diagnostics"))
    trace.write("01_collected_accessions.json", compact)
    assert (trace.directory / "01_collected_accessions.json").read_text() == json.dumps(expected, indent=2)


@pytest.mark.parametrize("inline", [True, False])
def test_unindexed_package_preserves_canonical_nested_field_order(tmp_path, inline):
    import json
    import sqlite3

    store = CheckpointStore(tmp_path / "state.sqlite")
    adapter = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1")))
    record = {"datalink_id": "GSE1"}
    adapter.collect([record], store)
    saved = store.get("metadata_conversion", "geo:GSE1")
    payload = saved["payload"]
    package = payload["packages"][0]
    package["series"] = dict(reversed(list(package["series"].items())))
    if inline:
        with sqlite3.connect(store.path) as db:
            db.execute("UPDATE checkpoint_items SET payload=? WHERE stage='metadata_conversion' AND item_key='geo:GSE1'",
                       (json.dumps(payload),))
    else:
        store.put("metadata_conversion", "geo:GSE1", 0, "available", payload=payload)
    eager = adapter.records(record, saved)
    restored = adapter.collect([record], store, cached_only=True)
    assert json.dumps(restored) == json.dumps(eager)
