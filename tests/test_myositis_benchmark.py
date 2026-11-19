from copy import deepcopy
import json
from pathlib import Path

import pytest

from benchmark_ThematicAtlases.benchmark_myositis import pilot


def test_ncbi_identity_reports_and_uses_configured_defaults(monkeypatch):
    from meta_standards_converter.helpers.request_helper import DEFAULT_NCBI_EMAIL
    monkeypatch.delenv('NCBI_EMAIL', raising=False)
    monkeypatch.delenv('NCBI_TOOL', raising=False)
    monkeypatch.delenv('NCBI_API_KEY', raising=False)
    identity = pilot.ncbi_identity()
    assert identity['discovery']['email'] == DEFAULT_NCBI_EMAIL
    assert identity['discovery']['tool'] == 'ThematicAtlases'
    assert identity['conversion']['tool'] == 'meta_standards_converter'
    assert identity['discovery']['api_key_configured'] is False
    monkeypatch.setenv('NCBI_EMAIL', 'invalid')
    with pytest.raises(ValueError, match='email'):
        pilot.ncbi_identity()


def test_conversion_counts_rows_without_identifiers_and_qualifies_namespaces():
    result = pilot.conversion_statistics({'key':'geo:GSE1', 'status':'available',
        'payload':{'packages':[{'sample':[{'iid':'GSM1'}, {}]}],
                   'outcome':{'completeness':'partial'}}})
    assert result['sample_rows'] == 2
    assert result['distinct_sample_identifiers'] == 1
    assert result['rows_without_sample_identifier'] == 1
    assert result['sample_identifiers'] == ['geo:GSM1']


def test_frozen_replay_preserves_legacy_unknowns_and_source_without_network(tmp_path):
    from benchmark_ThematicAtlases.benchmark_myositis.replay import replay_frozen
    source, destination = tmp_path / 'source', tmp_path / 'destination'
    source.mkdir()
    fixture = Path(__file__).parent / 'fixtures/contracts/atlas-document-v1_1.json'
    original = pilot.read_json(fixture)
    pilot.write_json(source / 'atlas.json', original)
    pilot.write_json(source / 'harmonization_details.json', [])
    replay_frozen(destination, source)
    rebuilt = pilot.read_json(destination / 'replay/reprojected_atlas.json')
    assert rebuilt['schema_version'] == '1.2'
    assert [d['metadata'] for d in rebuilt['datasets']] == [d['metadata'] for d in original['datasets']]
    assert all(d.get('metadata_status') is None for d in rebuilt['datasets'])
    assert pilot.read_json(destination / 'replay/audit.json')['source_metadata_unchanged']


@pytest.mark.parametrize("count,allowed", [(0, False), (1, True), (49, True), (50, False)])
def test_candidate_gate(count, allowed):
    rows = [{"datalink_id": f"GSE{i}"} for i in range(count)]
    inventory = pilot.target_inventory(rows)
    if allowed:
        pilot.require_small(inventory)
    else:
        with pytest.raises(ValueError, match="no truncation"):
            pilot.require_small(inventory)


def test_gate_uses_repository_review_identity_and_keeps_mirror_distinction():
    result = pilot.target_inventory([{"datalink_id": value} for value in
        ["gse3112", "GSE3112", "E-GEOD-3112", "GSM1", "EGAS50000000310"]])
    assert result["count"] == 2
    assert result["duplicate_records"] == {"GSE3112": 2}
    assert result["unsupported"] == ["EGAS50000000310", "GSM1"]


def test_runtime_mismatch_blocks_revision_and_source_drift():
    identity = {"python": "3", "executable": "/venv/python", "packages": {
        "TA": {"version": "6", "origin": "/src/TA", "source_hashes": {"a.py": "abc"}, "git_revision": "1"}}}
    other = deepcopy(identity)
    other["packages"]["TA"]["git_revision"] = "2"
    with pytest.raises(ValueError, match="git_revision"):
        pilot.require_runtime(identity, other)
    other["packages"]["TA"]["source_hashes"]["a.py"] = "def"
    with pytest.raises(ValueError, match="runtime mismatch"):
        pilot.require_runtime(identity, other)


def test_runtime_mismatch_blocks_dependency_version_or_metadata_drift():
    identity = {"python": "3", "executable": "/venv/python", "packages": {},
                "dependencies": {"requests": {"version": "1", "requires_dist": []}}}
    changed = deepcopy(identity)
    changed["dependencies"]["requests"]["version"] = "2"
    with pytest.raises(ValueError, match="dependencies"):
        pilot.require_runtime(identity, changed)


def test_empty_wal_is_not_uncommitted_data(tmp_path):
    (tmp_path / "sqlite").mkdir()
    wal = tmp_path / "sqlite/ontologies.sqlite3-wal"
    wal.touch()
    pilot.require_quiescent_snapshot(tmp_path)
    wal.write_bytes(b"uncheckpointed frames")
    with pytest.raises(ValueError, match="uncommitted"):
        pilot.require_quiescent_snapshot(tmp_path)


def test_references_require_complete_independent_evidence():
    inventory = {"accessions": ["GSE1"]}
    references = {"reference_type": "agent-reviewed, not expert gold standard", "assessments": [
        {"accession": "GSE1", "label": "unsure", "evidence": ["source#sample"], "rationale": "Tissue unknown"}]}
    pilot.require_references(references, inventory)
    references["assessments"].append(references["assessments"][0])
    with pytest.raises(ValueError, match="each candidate exactly once"):
        pilot.require_references(references, inventory)


def test_failed_review_is_not_a_negative_and_conflicts_remain_visible():
    def item(status, decision):
        return {"status": status, "payload": {"accession_assessments": [{"accession": "GSE1", "decision": decision}]}}
    assert pilot.review_assessments([item("terminal_error", "exclude")]) == {}
    assert pilot.review_assessments([item("available", "qualifies"), item("available", "exclude")]) == {
        "GSE1": ["not_relevant", "relevant"]}


def test_cached_store_refuses_download_and_missing_indexes():
    cls = pilot.cache_only_store_class()
    store = object.__new__(cls)
    store.local_index_status = lambda name: "missing"
    store.complete_index_path = lambda name: None
    for operation in (lambda: store.download("x"), lambda: store.index_framework("x"), lambda: store.build_rag_index("x")):
        with pytest.raises(RuntimeError, match="cache-only"):
            operation()


def test_cache_only_lookup_cannot_build_missing_full_text_index():
    from contextlib import contextmanager
    from threading import RLock
    from types import SimpleNamespace
    store = object.__new__(pilot.cache_only_store_class())
    store._fts_ready_lock = RLock()
    store._fts_ready_frameworks = set()
    store._fts_framework_has_rows = lambda connection, name: False
    @contextmanager
    def connection():
        yield SimpleNamespace(execute=lambda *args: [], commit=lambda: None)
    store._sqlite_connection = connection
    with pytest.raises(RuntimeError, match='cache-only.*full-text'):
        store._ensure_fts_framework('uberon')


@pytest.mark.parametrize('indexed,ready', [(0,False), (1,False), (2,True), (3,False)])
def test_full_text_preflight_requires_complete_matching_coverage(tmp_path, indexed, ready):
    import sqlite3
    from types import SimpleNamespace
    path = tmp_path/'ontology.sqlite3'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE terms(ontology_id TEXT)')
        connection.execute('CREATE TABLE term_search(ontology_id TEXT)')
        connection.executemany('INSERT INTO terms VALUES (?)',[('uberon',)]*2)
        connection.executemany('INSERT INTO term_search VALUES (?)',[('uberon',)]*indexed)
    store=SimpleNamespace(sqlite_path=path,ontology_frameworks={'uberon':{}})
    if ready:
        assert pilot.require_full_text_indexes(store) == {'uberon':2}
        assert store._benchmark_verified_fts == {'uberon'}
    else:
        with pytest.raises(RuntimeError,match='compatible full-text'):
            pilot.require_full_text_indexes(store)


def test_cached_index_preserves_the_database_path_return_contract(tmp_path):
    store = object.__new__(pilot.cache_only_store_class())
    store.local_index_status = lambda name: "ready"
    store.sqlite_path = tmp_path / "ontologies.sqlite3"
    store.source_fingerprint = lambda name: {"path": str(tmp_path / "source.json")}
    assert store.index_framework("uberon") == tmp_path / "ontologies.sqlite3"


def test_phase_resumes_metadata_before_review_and_retains_partial(monkeypatch, tmp_path):
    class Views:
        def discovery(self): return [{"datalink_id": "GSE1"}]
        def metadata(self): return [{"datalink_id": "GSE1", "metadata_status": "partial"}]
        def resolved_queries(self): return ["query"]
        def publications(self): return []
    calls = []
    class Atlas:
        def resume(self, **kwargs): calls.append(kwargs)
    config = {"runtime": {}, "models": {}}
    pilot.write_json(tmp_path / "configuration.json", config)
    monkeypatch.setattr(pilot, "runtime_identity", lambda: {})
    monkeypatch.setattr(pilot, "require_runtime", lambda *args: None)
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    monkeypatch.setattr(pilot, "trace_directory", lambda root: Path("run-1"))
    monkeypatch.setattr(pilot, "make_atlas", lambda *args: Atlas())
    pilot.run_phase(tmp_path, "metadata")
    assert calls[0]["stop_after"] == "metadata"
    saved = json.loads((tmp_path / "metadata-evidence.json").read_text())
    assert saved["records"][0]["metadata_status"] == "partial"


def test_missing_references_prevent_model_runtime_construction(monkeypatch, tmp_path):
    class Views:
        def metadata(self): return [{"datalink_id": "GSE1"}]
    pilot.write_json(tmp_path / "configuration.json", {"runtime": {}})
    monkeypatch.setattr(pilot, "runtime_identity", lambda: {})
    monkeypatch.setattr(pilot, "require_runtime", lambda *args: None)
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    monkeypatch.setattr(pilot, "make_atlas", lambda *args: pytest.fail("must not create clients"))
    with pytest.raises(FileNotFoundError):
        pilot.run_phase(tmp_path, "complete")


def test_resume_expansion_cannot_cross_sealed_review_gate(monkeypatch, tmp_path):
    class Views:
        def metadata(self): return [{"datalink_id": f"GSE{i}"} for i in range(50)]
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    with pytest.raises(ValueError, match="50 review targets"):
        pilot.require_review_ready(tmp_path)
    Views.metadata = lambda self: [{"datalink_id": "GSE2"}]
    pilot.write_json(tmp_path / "references.json", {
        "reference_type": "agent-reviewed, not expert gold standard", "assessments": [
            {"accession": "GSE1", "label": "unsure", "rationale": "unknown", "evidence": ["source"]}]})
    with pytest.raises(ValueError, match="each candidate exactly once"):
        pilot.require_review_ready(tmp_path)


def test_parent_child_sample_overlap_is_not_counted_as_distinct_donors():
    records = [{"datalink_id": name, "accession_metadata": [{"sample": [{"iid": value} for value in ids]}]}
               for name, ids in [("GSE1", ["GSM1", "GSM2"]), ("GSE2", ["GSM1"])]]
    result = pilot.sample_inventory(records)
    assert result["sample_rows"] == 3
    assert result["distinct_sample_identifiers"] == 2
    assert result["identifiers_shared_between_accessions"] == 1
    assert result["by_accession"]["GSE1"]["identifiers"] == ["geo:GSM1", "geo:GSM2"]


def test_coverage_uses_distinct_supported_repository_identities():
    result = pilot.repository_coverage([{"datalink_id": value} for value in
                                       ["GSE1", "gse1", "E-MTAB-2", "SRP1"]])
    assert result["geo"]["count"] == result["arrayexpress"]["count"] == 1
    assert result["geo"]["provider"] == "NCBI GEO"


def test_harmonization_outcomes_preserve_failure_and_pending_review():
    rows = pilot.harmonization_outcomes([
        {"datalink_id": "GSE2", "run_status": "error", "error": {"code": "failed"}},
        {"datalink_id": "GSE1", "run_status": "completed", "review_required": True,
         "harmonization_targets": [{"ontology_match": True}, {"ontology_match": False}, {},
                                   {"ontology_match": False, "harmonization_status": "skipped"}],
         "pending_review": [{"field": "tissue"}]}])
    assert rows[0]["pending_review_count"] == 1
    assert rows[0]["target_count"] == 4
    assert rows[0]["matched_target_count"] == rows[0]["unmatched_target_count"] == rows[0]["unscored_target_count"] == 1
    assert rows[0]["skipped_target_count"] == 1
    assert rows[0]["review_required"] is True
    assert rows[1]["error"] == {"code": "failed"}


def test_raw_model_output_cannot_override_a_validated_decision():
    item = {"status": "available", "payload": {"review": {
        "accession_assessments": [{"accession": "GSE1", "decision": "uncertain"}],
        "raw_review": {"accession_assessments": [{"accession": "GSE1", "decision": "qualifies"}]}}}}
    assert pilot.review_assessments([item]) == {"GSE1": ["unsure"]}


def test_relationships_report_mirrors_and_parent_links_without_cohort_estimates():
    records = [{"datalink_id": "E-GEOD-1"}, {"datalink_id": "GSE1", "accession_metadata": {
        "series": {"iid": "GSE1", "relation": [{"type": "SubSeries of", "target": "GSE2"}]}}}]
    result = pilot.relationship_inventory(records)
    assert result["geo_mirrors"] == [{"mirror": "E-GEOD-1", "geo": "GSE1", "both_present": True}]
    assert result["series_relationships"] == [{"source": "GSE1", "relation": "SubSeries of", "target": "GSE2"}]
    assert result["independent_cohorts"] is None


def test_report_reproduces_saved_evidence_without_network(monkeypatch, tmp_path):
    import socket
    class Store:
        def items(self, stage):
            return [{"key": "geo:GSE1", "status": "available", "payload": {
                "outcome": {"execution": "succeeded", "completeness": "partial", "diagnostics": []},
                "provenance": {"accession": "GSE1"}, "packages": []}}] if stage == "metadata_conversion" else []
    class Views:
        store = Store()
        def discovery(self): return [{"datalink_id": "GSE1"}]
        def metadata(self, *, accessions=None): return accessions
        def review(self, *, accessions=None): return {"accessions": accessions}
        def resolved_queries(self): return ["frozen query"]
        def publications(self): return []
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network forbidden"))
    pilot.write_json(tmp_path / "configuration.json", {})
    one = pilot.build_report(tmp_path)
    two = pilot.build_report(tmp_path)
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)
    assert one["conversions"][0]["completeness"] == "partial"
    assert one["completion"] is None
    assert one['conversion_invocations']['observed_invocations'] == 0
    assert one['review_agreement']['comparable'] == 0
    assert one['review_agreement']['agreement_rate'] is None


def test_conversion_retries_use_source_and_invocation_identity():
    from benchmark_ThematicAtlases.benchmark_myositis.metrics import conversion_invocation_statistics
    def event(source, run):
        return {'event_type':'conversion_finished', 'run_id':run, 'attributes':{'source':source}}
    records = [event('GSE1', 'a'), event('GSE1', 'b'), event('GSE1', 'b'),
               event('E-GEOD-1', 'c'), event(None, 'd'),
               {'event_type':'provider_request', 'run_id':'e', 'attributes':{'attempts':5}}]
    result = conversion_invocation_statistics(records)
    assert result['observed_invocations'] == 3
    assert result['observed_logical_retries'] == 1
    assert result['duplicate_terminal_events'] == 1
    assert result['unidentified_terminal_events'] == 1
    assert result['by_source']['GSE1'] == {'invocations':2, 'logical_retries':1}
    assert result['by_source']['E-GEOD-1'] == {'invocations':1, 'logical_retries':0}


def test_report_marks_workload_pause_and_unstarted_evaluation(monkeypatch, tmp_path):
    class Store:
        def items(self, stage): return []
    class Views:
        store = Store()
        def discovery(self): return [{'datalink_id':'GSE1'}]
        def metadata(self, *, accessions=None): return accessions
        def review(self, *, accessions=None): return {'accessions':accessions}
        def resolved_queries(self): return ['frozen query']
        def publications(self): return []
    monkeypatch.setattr(pilot, 'views_for', lambda root: Views())
    pilot.write_json(tmp_path/'configuration.json', {})
    pause = {'phase':'complete', 'reason':'sample ceiling', 'inventory_preserved':True}
    pilot.write_json(tmp_path/'paused.json', pause)
    report = pilot.build_report(tmp_path)
    assert report['execution_state'] == 'paused'
    assert report['pause'] == pause
    assert report['evaluation_coverage'] == {
        'review_checkpoint_count':0, 'harmonization_checkpoint_count':0,
        'published':False, 'retained_scope':'Unreviewed candidates; no review checkpoint exists.'}
    assert report['candidate_samples']['sample_rows'] == 0
    assert report['unresolved_items'] == [{'kind':'workload_pause', 'phase':'complete',
        'reason':'sample ceiling', 'evidence':'paused.json',
        'action':'Refine the query or obtain an explicit workload-limit change before continuing.'}]


@pytest.mark.parametrize('outcome', ['completed', 'paused', 'failed', 'interrupted'])
def test_phase_console_reports_bounded_lifecycle_without_exception_details(monkeypatch, tmp_path, caplog, outcome):
    import logging
    errors = {'paused':pilot.WorkloadPause('private pause detail'),
              'failed':RuntimeError('private failure detail'),
              'interrupted':KeyboardInterrupt('private interrupt detail')}
    def phase(root, name):
        if outcome in errors:
            raise errors[outcome]
        return 'result'
    monkeypatch.setattr(pilot, '_run_phase', phase)
    caplog.set_level(logging.INFO, logger=pilot.__name__)
    if outcome in errors:
        with pytest.raises(type(errors[outcome])):
            pilot.run_phase(tmp_path, 'metadata')
    else:
        assert pilot.run_phase(tmp_path, 'metadata') == 'result'
    messages = [r.getMessage() for r in caplog.records if r.name == pilot.__name__]
    assert len(messages) == 2
    assert 'phase=metadata state=started' in messages[0]
    assert f'phase=metadata state={outcome}' in messages[1]
    assert 'private' not in ' '.join(messages)


def test_report_preserves_failed_conversion_identity_and_diagnostics(monkeypatch, tmp_path):
    failure = {"source": "E-MTAB-2141", "provider": "biostudies", "execution": "failed",
               "completeness": "unknown", "validation": "invalid",
               "error": {"error_type": "MINiMLCompatibilityError", "retry_category": "terminal"},
               "diagnostics": [{"code": "invalid_metadata", "message": "External protocol reference"}]}
    class Store:
        def items(self, stage):
            return [{"key": "arrayexpress:E-MTAB-2141", "status": "terminal_error",
                     "payload": {"last_failure": failure, "packages": []}}] if stage == "metadata_conversion" else []
    class Views:
        store = Store()
        def discovery(self): return [{"datalink_id": "E-MTAB-2141"}]
        def metadata(self, *, accessions=None): return accessions
        def review(self, *, accessions=None): return {"accessions": accessions}
        def resolved_queries(self): return []
        def publications(self): return []
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    pilot.write_json(tmp_path / "configuration.json", {})
    row = pilot.build_report(tmp_path)["conversions"][0]
    assert row["accession"] == "E-MTAB-2141"
    assert row["execution"] == "failed"
    assert row["provider"] == "biostudies"
    assert row["diagnostic_codes"] == {"invalid_metadata": 1}
    assert row["last_failure"] == failure


def test_report_counts_uncertain_review_as_unresolved(monkeypatch, tmp_path):
    class Store:
        def items(self, stage):
            return [{"status": "available", "payload": {"review": {"accession_assessments": [
                {"accession": "GSE1", "decision": "uncertain"}]}}}] if stage == "thematic_review" else []
    class Views:
        store = Store()
        def discovery(self): return [{"datalink_id": "GSE1"}]
        def metadata(self, *, accessions=None): return accessions
        def review(self, *, accessions=None): return {"accessions": accessions}
        def resolved_queries(self): return []
        def publications(self): return []
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    pilot.write_json(tmp_path / "configuration.json", {})
    pilot.write_json(tmp_path / "references.json", {"assessments": [{"accession": "GSE1", "label": "relevant"}]})
    summary = pilot.build_report(tmp_path)["review_agreement"]
    assert summary["agree"] == 0
    assert summary["unresolved_or_conflicting"] == 1
    assert summary["uncertain"] == 1
    assert summary['comparable'] == 0
    assert summary['agreement_rate'] is None


def test_agreement_does_not_score_missing_conflicting_or_ambiguous_decisions(monkeypatch, tmp_path):
    observed = {'GSE1':['relevant'], 'GSE2':['not_relevant'], 'GSE3':['unsure'],
                'GSE4':['relevant'], 'GSE6':['not_relevant', 'relevant']}
    class Store:
        def items(self, stage): return []
    class Views:
        store = Store()
        def discovery(self): return [{'datalink_id':f'GSE{i}'} for i in range(1, 7)]
        def metadata(self, *, accessions=None): return accessions
        def review(self, *, accessions=None): return {'accessions':accessions}
        def resolved_queries(self): return []
        def publications(self): return []
    monkeypatch.setattr(pilot, 'views_for', lambda root: Views())
    monkeypatch.setattr(pilot, 'review_assessments', lambda items: observed)
    pilot.write_json(tmp_path/'configuration.json', {})
    pilot.write_json(tmp_path/'references.json', {'assessments':[
        {'accession':f'GSE{i}', 'label':'unsure' if i == 4 else 'relevant'} for i in range(1, 7)]})
    report = pilot.build_report(tmp_path)
    assert [r['agreement'] for r in report['review_comparisons']] == [True, False, None, None, None, None]
    summary = report['review_agreement']
    assert summary['comparable'] == 2
    assert summary['agree'] == summary['disagree'] == 1
    assert summary['agreement_rate'] == .5
    assert summary['reference_ambiguous'] == 1
    assert summary['missing'] == summary['uncertain'] == summary['conflicting'] == 1


def test_reconstruction_uses_checkpoints_without_final_atlas_or_network(monkeypatch, tmp_path):
    import socket
    class Views:
        def harmonization(self, *, datasets=None):
            return {"accessions": [{"datalink_id": "GSE1", "metadata_repository": "geo",
                                    "metadata_status": "unavailable"}], "publication_texts": {}}, []
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    monkeypatch.setattr(pilot, "trace_directory", lambda root: tmp_path / "trace")
    pilot.write_json(tmp_path / "trace/02_reviewed_datasets.json", {"accessions": [], "publication_texts": {}})
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network forbidden"))
    pilot.write_json(tmp_path / "completion-envelope.json", {
        "atlas": {"atlas_id": "pilot", "title": "Pilot", "theme": "myositis"},
        "run": {"run_id": "run-1", "created_at": "2026-11-17T00:00:00Z", "status": "complete",
                "config": {"queries": ["frozen"], "metadata_repositories": ["geo"], "options": {}}}})
    result = pilot.reconstruct_atlas(tmp_path)
    assert result["datasets"][0]["dataset_id"] == "GSE1"
    assert result == pilot.reconstruct_atlas(tmp_path)
    assert not (tmp_path / "atlas.json").exists()


def test_reconstruction_preserves_frozen_live_input_when_metadata_projection_differs(monkeypatch, tmp_path):
    from support.metadata_conversion import package
    frozen = {"accessions": [{"datalink_id": "GSE1", "metadata_repository": "geo",
        "metadata_status": "available", "accession_metadata": package("GSE1")}],
        "publication_texts": {}}
    frozen["accessions"][0]["accession_metadata"]["series"]["title"] = "Frozen live input"
    projected = deepcopy(frozen)
    projected["accessions"][0]["metadata_status"] = "partial"
    projected["accessions"][0]["accession_metadata"]["series"]["title"] = "Reprojected input"
    class Views:
        def harmonization(self, *, datasets=None):
            return deepcopy(projected if datasets is None else datasets), []
    monkeypatch.setattr(pilot, "views_for", lambda root: Views())
    monkeypatch.setattr(pilot, "trace_directory", lambda root: tmp_path / "trace")
    pilot.write_json(tmp_path / "trace/02_reviewed_datasets.json", frozen)
    pilot.write_json(tmp_path / "completion-envelope.json", {
        "atlas": {"atlas_id": "pilot", "title": "Pilot", "theme": "myositis"},
        "run": {"run_id": "run-1", "created_at": "2026-11-17T00:00:00Z", "status": "partial",
                "config": {"queries": ["frozen"], "metadata_repositories": ["geo"], "options": {}}}})
    dataset = pilot.reconstruct_atlas(tmp_path)["datasets"][0]
    assert dataset["metadata"]["series"]["title"] == "Frozen live input"
    assert dataset["diagnostics"] == []


def test_published_target_inventory_keeps_native_and_detailed_counts_distinct():
    atlas = {"datasets": [{"dataset_id": "GSE1", "harmonization": {"targets": []}},
                          {"dataset_id": "GSE2", "harmonization": None}]}
    details = [{"datalink_id": "GSE1", "harmonization_targets": [{"field_path": "x"}, {"field_path": "y"}]}]
    assert pilot.published_target_inventory(atlas, details) == [
        {"accession": "GSE1", "native_target_count": 0, "detail_target_count": 2, "detail_occurrence_count": 2, "unresolved_occurrence_count": 0, "reconciled": False},
        {"accession": "GSE2", "native_target_count": 0, "detail_target_count": 0, "detail_occurrence_count": 0, "unresolved_occurrence_count": 0, "reconciled": True},
    ]


@pytest.mark.parametrize('rows,allowed', [(6436, True), (6437, True), (6438, False)])
def test_sample_workload_boundary_counts_rows_without_identifiers(rows, allowed):
    records = [{'datalink_id': 'GSE1', 'accession_metadata': {'sample': [{}] * rows}}]
    inventory = pilot.sample_inventory(records)
    assert inventory['sample_rows'] == rows
    if allowed:
        pilot.require_sample_volume(inventory)
    else:
        with pytest.raises(ValueError, match='no truncation'):
            pilot.require_sample_volume(inventory)


def test_sample_identifiers_include_namespace_and_package_list_shape():
    records = [{'datalink_id': name, 'metadata_repository': repository,
        'accession_metadata': {'packages': [{'sample': [{'iid': 'S1'}]}]}}
        for name, repository in [('GSE1', 'geo'), ('E-MTAB-1', 'arrayexpress')]]
    result = pilot.sample_inventory(records)
    assert result['sample_rows'] == result['distinct_sample_identifiers'] == 2
    assert result['by_accession']['GSE1']['identifiers'] == ['geo:GSE1:S1']


def test_projection_report_reconciles_occurrences_with_explicit_unresolved():
    atlas = {'datasets': [{'dataset_id': 'GSE1', 'harmonization': {'targets': [{'path':'/a'}]},
        'diagnostics': [{'code':'harmonization_projection_unresolved'}]}]}
    details = [{'datalink_id':'GSE1', 'harmonization_targets': [{'occurrences':[{'path':'/a'},{'path':'/b'}]}]}]
    row, = pilot.published_target_inventory(atlas, details)
    assert row['detail_occurrence_count'] == 2
    assert row['unresolved_occurrence_count'] == 1
    assert row['reconciled'] is True


def test_conflicting_duplicate_distribution_records_fail_preflight():
    rows = [{'name':'agentic-curator','version':'6','requires_dist':['MSC>=9']},
            {'name':'agentic_curator','version':'6','requires_dist':['MSC<9']}]
    with pytest.raises(ValueError, match='conflicting distribution'):
        pilot.require_consistent_distributions(rows)
    pilot.require_consistent_distributions([rows[0], dict(rows[0])])


def test_report_timing_never_adds_nested_complete_and_review():
    from benchmark_ThematicAtlases.benchmark_myositis.metrics import elapsed_statistics
    measurements=[{'phase':phase,'started_at':start,'completed_at':end} for phase,start,end in
                  [('metadata',0,5),('complete',10,30),('review',10,15),('harmonization-and-publication',15,30)]]
    report=elapsed_statistics(measurements)
    assert report['atlas_active_wall_seconds'] == 25
    assert report['atlas_elapsed_including_pauses_seconds'] == 30
    assert report['between_phase_pause_seconds'] == 5


def test_model_cost_counts_visible_and_thinking_separately_and_preserves_missing():
    from benchmark_ThematicAtlases.benchmark_myositis.metrics import cost_estimate, model_statistics
    call={'call_name':'test', 'execution':'succeeded', 'response':{'model':'gemini-2.5-flash',
         'generation_config':{'max_output_tokens':65536,'thinking_config':{'thinking_budget':-1}}},
         'raw_response':{'usage_metadata':{'prompt_token_count':100,'candidates_token_count':10,'thoughts_token_count':20}}}
    assert cost_estimate([call], [])['generation_reported_usage_estimate'] == pytest.approx(.000105)
    assert cost_estimate([], [])['generation_reported_usage_estimate'] is None
    assert cost_estimate([call], [])['embedding_reported_usage_estimate'] is None
    row = model_statistics([call])['by_stage']['test']
    assert row['thinking_tokens']==20 and row['output_tokens']==10


def test_model_statistics_do_not_report_missing_counters_as_zero():
    from benchmark_ThematicAtlases.benchmark_myositis.metrics import model_statistics
    row = model_statistics([{'call_name':'failed', 'execution':'failed'}])['by_stage']['failed']
    assert row['provider_attempts'] is None
    assert row['thinking_tokens'] is None
    assert row['output_tokens'] is None
    assert row['reported_usage_calls'] == 0


def test_text_coverage_uses_nested_publication_evidence():
    items = [{'status':'available', 'payload':{'publication':publication}} for publication in [
        {'text_source':'fullTextXML', 'full_text_status':'available'},
        {'text_source':'abstractText', 'full_text_status':'missing_pmcid'},
        {'text_source':'none', 'full_text_status':'unavailable'}]]
    result = pilot.publication_text_coverage(items)
    assert result['coverage'] == {'full_text':1, 'abstract_only':1, 'unavailable':1}
    assert result['text_sources']['fullTextXML'] == 1


def test_unresolved_report_retains_intentional_skips_and_unknowns():
    from benchmark_ThematicAtlases.benchmark_myositis.metrics import unresolved_items
    rows=unresolved_items({'datasets':[{'dataset_id':'GSE1','metadata_status':None}], 'publications':[]},
        [{'datalink_id':'GSE1','harmonization_targets':[{'id':'t','harmonization_status':'skipped','ontology_match':False}]}])
    assert rows[0]['status'] is None
    assert rows[1]['intentional_skip'] is True
    assert rows[1]['evidence']=='harmonization_details.json#/0/harmonization_targets/0'
