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
