import json

import pytest
from ThematicAtlases.runtime import review_metadata
from ThematicAtlases.runtime.evidence import reference_text, text_hash
from ThematicAtlases.runtime.review_usage import ReviewLimit, ReviewUsage
from test_complete_review import setup_papers


def trial_store(tmp_path):
    store, factory, rows = setup_papers(tmp_path)
    store.set_meta("fibrosis_review_trial", {"version": 1, "papers": 5, "tokens": 300000, "failures": 4})
    for i in (1, 2):
        key = f"MED:{i}"
        payload = store.get("publication_text", key)["payload"]
        from ThematicAtlases.integrations.europe_pmc import PUBLICATION_TEXT_CONTRACT_VERSION
        payload.update(extraction_enabled=True, records=[], text_sha256=text_hash("sample data"),
                       contract_version=PUBLICATION_TEXT_CONTRACT_VERSION)
        payload["publication"]["full_text_status"] = "missing_pmcid"
        store.put("publication_text", key, i, "available", payload)
    review_metadata.record_links(store, rows, factory.build_collector(), ["geo"])
    return store, factory, rows


def test_sealed_overlap_has_one_runner_with_a_managed_reviewer(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from ThematicAtlases.runtime import contracts
    from ThematicAtlases.runtime.runner import RunnerBusy, trace_runner

    directory = tmp_path / "trace"
    directory.mkdir()
    (directory / "00_run_manifest.json").write_text("{}")
    operating = {"TA_RUNNER_MODE": "overlap", "TA_REVIEW_PAPER_LIMIT": "5",
                 "SCIENTIFIC_PROVIDER_SHARED_LIMITS": "atlas", "TA_METADATA_WORKERS": "1"}
    for name, value in operating.items():
        monkeypatch.setenv(name, value)
    manifest = {"runtime_provenance": {"implementation_transitions": [{"operating_settings": operating}]}}
    monkeypatch.setattr(contracts, "validate_trace", lambda _: manifest)
    def competing():
        with trace_runner(directory, "standalone metadata"):
            pass
    with trace_runner(directory, "managed workflow"), ThreadPoolExecutor(1) as executor:
        with pytest.raises(RunnerBusy, match="managed workflow"):
            executor.submit(competing).result(timeout=3)


def test_future_retry_and_disabled_extraction_block_all_review(tmp_path):
    from ThematicAtlases.runtime.settled_review import inspect_paper
    store, factory, rows = trial_store(tmp_path)
    assert inspect_paper(store, "1").ready
    payload = store.get("publication_text", "MED:1")["payload"]
    store.put("publication_text", "MED:1", 1, "retryable_error", {**payload, "next_retry_at": 4102444800})
    assert not inspect_paper(store, "1").ready
    store.put("publication_text", "MED:1", 1, "available", {**payload, "extraction_enabled": False})
    assert not inspect_paper(store, "1").ready
    assert not inspect_paper(store, "2").ready


def test_final_filter_drops_a_decision_if_collection_resumes(tmp_path):
    from ThematicAtlases.runtime import settled_review
    store, _, _ = trial_store(tmp_path)
    proof = settled_review.inspect_paper(store, "1")
    texts = {"1": {"agentic_curator": {"judgement": "not relevant"}}}
    context = {"1": {"collected_evidence_sha256": proof.identity,
                      "collected_study_attempts": proof.inputs["attempts"]}}
    assert settled_review.current_decisions(store, texts, context) == texts
    item = store.get("publication_text", "MED:1")
    store.put("publication_text", "MED:1", 1, "retryable_error", item["payload"])
    assert not settled_review.current_decisions(store, texts, context)


def test_missing_token_preflight_pauses_before_a_generation(tmp_path):
    store, _, _ = trial_store(tmp_path)
    ledger = ReviewUsage(store)
    with pytest.raises(ReviewLimit, match="Token reservation unavailable"):
        ledger.event("preflight_failed", {"call_id": "unused", "error_type": "TimeoutError"})
    with store._connection() as db:
        assert db.execute("SELECT count(*) FROM review_model_calls").fetchone()[0] == 0


def test_404_is_settled_but_failed_extraction_or_unknown_error_is_not(tmp_path):
    from ThematicAtlases.runtime.settled_review import settled_text
    store, _, _ = trial_store(tmp_path)
    item = store.get("publication_text", "MED:1")
    item["payload"]["publication"]["full_text_status"] = "unavailable"
    item.update(status="terminal_error",error_type="HTTPError",error=json.dumps({"http_status":404}))
    assert settled_text(item)
    item["error"] = json.dumps({"http_status":500,"item_id":"404"})
    assert not settled_text(item)
    item["payload"]["text_sha256"]="stale"
    item["status"]="available"
    assert not settled_text(item)


def test_legacy_pmc_xml_404_waits_for_the_alternate_route(tmp_path):
    from ThematicAtlases.runtime.settled_review import settled_text
    store, _, _ = trial_store(tmp_path)
    item = store.get("publication_text", "MED:1")
    item.update(status="terminal_error", error=json.dumps({"provider":"Europe PMC","http_status":404}))
    item["payload"]["publication"].update(pmcid="PMC123", full_text_status="unavailable")
    assert not settled_text(item)
    item["payload"]["pmc_text_policy"] = 1
    unavailable = {"status":"terminal_error", "http_status":404}
    item["payload"]["pmc_text_attempts"] = {"fullTextXML":unavailable}
    assert not settled_text(item)
    item["payload"]["pmc_text_attempts"]["ncbiBioC"] = unavailable
    assert settled_text(item)
    item["payload"]["contract_version"] = 1
    assert not settled_text(item)


def test_later_series_updates_the_early_and_final_proof(tmp_path):
    from ThematicAtlases.runtime.settled_review import inspect_paper
    from ThematicAtlases.workflows.collection_overlap import PublicationFrontier
    store, factory, rows = trial_store(tmp_path)
    rows = [{"datalink_id":"GSM9", "publications":[rows[0]["publications"][0]]}]
    collector=factory.build_collector()
    review_metadata.record_links(store,rows,collector,["geo"])
    store.put("geo_resolution","GSM9",1,"available",{"gse_accessions":["GSE1"]})
    frontier=PublicationFrontier(rows,collector,["geo"],store)
    assert frontier.ready({"1"}) == {"1"} and inspect_paper(store,"1").ready
    store.put("geo_resolution","GSM9",1,"available",{"gse_accessions":["GSE1","GSE2"]})
    frontier.refresh(store,{"geo:GSE2"})
    assert not frontier.ready({"1"}) and not inspect_paper(store,"1").ready


def test_worker_pause_is_immediate_and_conversion_can_checkpoint(tmp_path,monkeypatch):
    from ThematicAtlases.workflows.collection_overlap import CollectionOverlap
    from ThematicAtlases.workflows.worker import stage_worker_activity_lock,StageWorkerBusy
    store, factory, _=trial_store(tmp_path)
    session=CollectionOverlap(store,factory,["geo"],{})
    def stopped(rows):
        raise ReviewLimit("four invalid generations")
    monkeypatch.setattr(session,"review",stopped)
    with stage_worker_activity_lock(tmp_path,"review"), pytest.raises(StageWorkerBusy):
        with stage_worker_activity_lock(tmp_path,"review"):
            pytest.fail("duplicate stage owner")
    session.start_review([])
    session.task.result(timeout=5)
    assert store.get_meta("fibrosis_review_pause")["reason"]=="four invalid generations"
    assert not store.get_meta("pipeline_position")["early_review"]
    store.put("species_screen","geo:GSE99",99,"available",{"decision":"saved"})
    session.close()
    assert store.get("species_screen","geo:GSE99")["status"]=="available"



def test_review_cannot_write_text_and_stale_commit_is_rejected(tmp_path):
    from ThematicAtlases.runtime.settled_review import inspect_paper, StaleEvidence
    store, _, _ = trial_store(tmp_path)
    proof = inspect_paper(store, "1")
    with pytest.raises(StaleEvidence):
        reference_text(store, "1", {"checkpoint_key": "MED:1", "text": "older abstract"})
    payload = store.get("publication_text", "MED:1")["payload"]
    assert payload["publication"]["text"] == "sample data"
    store.put("publication_text", "MED:1", 1, "pending", payload)
    with pytest.raises(StaleEvidence):
        proof.save("direct:1", 1, "available", {"unreachable": True})
    assert store.get("thematic_review", "direct:1") is None


def test_protected_review_targets_are_final_only(tmp_path):
    from ThematicAtlases.runtime.settled_review import final_only
    store, _, _ = trial_store(tmp_path)
    store.set_meta("review_repair/direct:1", {"attempt_count": 1, "sha256": "old"})
    store.set_meta("pipeline_position", {"stage": "metadata", "early_review": True})
    assert final_only(store, "direct:1")
    store.set_meta("pipeline_position", {"stage": "review", "early_review": False})
    assert not final_only(store, "direct:1")


def test_full_text_keeps_independently_collected_abstract_and_link_targets(tmp_path):
    from ThematicAtlases.runtime.review_trial import Trial
    from ThematicAtlases.runtime.settled_review import inspect_paper
    store, factory, rows = trial_store(tmp_path)
    item = store.get("publication_text", "MED:1")["payload"]
    item["publication"].update(text="Article body.", text_source="fullTextXML", full_text_status="available",
                               abstractText="Separate cohort annotation.", full_text_links=["https://example.org/dataset"])
    item["text_sha256"] = text_hash("Article body.")
    store.put("publication_text","MED:1",1,"available",item)
    review_metadata.record_links(store,rows,factory.build_collector(),["geo"])
    proof = inspect_paper(store,"1")
    assert proof.ready
    article = Trial(store).chunks(proof,"input").article("Article body.")
    assert "Separate cohort annotation." in article and "https://example.org/dataset" in article
    from ThematicAtlases.runtime.settled_review import current_decisions
    texts = {"1":{**proof.text, "agentic_curator":{"judgement":"unsure"}}}
    contexts = {"1":{"collected_evidence_sha256":proof.identity, "collected_study_attempts":proof.inputs["attempts"]}}
    delivery = current_decisions(store,texts,contexts,include_sections=True)["1"]
    assert delivery["text"] == article and delivery["review_text_sections"][-1]["field"] == "full_text_links/0"
    assert store.get("publication_text","MED:1")["payload"]["publication"]["text"] == "Article body."
    item["publication"]["abstractText"] = "A revised cohort annotation."
    store.put("publication_text","MED:1",1,"available",item)
    review_metadata.record_links(store,rows,factory.build_collector(),["geo"])
    revised = inspect_paper(store,"1")
    assert revised.ready and revised.identity != proof.identity


def test_reuse_requires_every_completed_chunk(tmp_path):
    from ThematicAtlases.runtime.review_trial import Trial
    from ThematicAtlases.runtime.settled_review import inspect_paper
    store, _, _ = trial_store(tmp_path)
    trial = Trial(store)
    proof = inspect_paper(store, "1")
    chunks = [{"sha256": str(i)*64, "sources": 1, "findings": 0} for i in (1, 2)]
    from agentic_curator.curators.thematic_reviewer.full_evidence import VERSION
    review = {"raw_review":{"evidence_coverage":{"version":VERSION,
              "chunks":chunks, "complete":True, "source_count":2}}}
    receipts = trial.chunks(proof, "input")
    receipts.put(chunks[0]["sha256"], [])
    assert not receipts.complete(review)
    receipts.put(chunks[1]["sha256"], [])
    assert receipts.complete(review)


def test_reserve_each_generation_and_count_papers_across_restarts(tmp_path):
    from ThematicAtlases.runtime.review_trial import Trial
    store, _, _ = trial_store(tmp_path)
    trial = Trial(store)
    for ref in range(5):
        trial.claim(str(ref))
    trial.claim("0")
    with pytest.raises(ReviewLimit):
        Trial(store).claim("sixth")
    fresh, _, _ = trial_store(tmp_path / "second")
    ledger = ReviewUsage(fresh)
    ledger.event("started", {"call_id":"first","publication_id":"1","token_reservation":299999})
    with pytest.raises(ReviewLimit):
        ledger.event("started", {"call_id":"unknown-predecessor","publication_id":"1","token_reservation":1})
    ledger.event("received", {"call_id":"first","usage":{"total_tokens":299999}})
    with pytest.raises(ReviewLimit):
        ledger.event("started", {"call_id":"second","publication_id":"1","token_reservation":2})
