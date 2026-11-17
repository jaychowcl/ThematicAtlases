from copy import deepcopy
import json
from pathlib import Path

import pytest

from benchmark_ThematicAtlases.benchmark_myositis import pilot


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


def test_runtime_mismatch_blocks_source_drift_but_records_harness_commits():
    identity = {"python": "3", "executable": "/venv/python", "packages": {
        "TA": {"version": "6", "origin": "/src/TA", "source_hashes": {"a.py": "abc"}, "git_revision": "1"}}}
    other = deepcopy(identity)
    other["packages"]["TA"]["git_revision"] = "2"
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
    assert result["by_accession"]["GSE1"]["identifiers"] == ["GSM1", "GSM2"]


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
    from test_metadata_conversion import package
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
        {"accession": "GSE1", "native_target_count": 0, "detail_target_count": 2},
        {"accession": "GSE2", "native_target_count": 0, "detail_target_count": 0},
    ]
