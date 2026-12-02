"""Trace-scoped admission requires a collected package from every linked study."""
from unittest.mock import Mock

import pytest

from ThematicAtlases.bootstrap import AtlasRuntimeFactory
from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.workflows.collection_overlap import PublicationFrontier
from support.metadata_conversion import Converter, outcome
from test_review_snapshot import Reviewer


def setup_papers(tmp_path):
    store = CheckpointStore(tmp_path / "atlas_run.sqlite3")
    store.set_meta("review_metadata_policy", "all_linked_complete")
    factory = AtlasRuntimeFactory(metadata_repositories=["geo"])
    pubs = [dict(source="MED", epmc_id=str(i), pmid=str(i), title="Fibrosis") for i in (1, 2)]
    records = [dict(datalink_id="GSE1", publications=pubs), dict(datalink_id="GSE2", publications=pubs[1:])]
    for i, pub in enumerate(pubs):
        ref = f"MED:{pub['pmid']}"
        store.put("publication_text", ref, i, "available", payload=dict(extraction_complete=True, publication={
            **pub, "text": "sample data", "text_source": "abstractText", "full_text_status": "unavailable"}))
        store.put("datalinks", ref, i, "available", payload={"rows": records})
        store.put("pubmed_gds_links", pub["pmid"], i, "no_data", payload={})
    conv = MetadataConversionAdapter("geo", converter=Converter(outcome("GSE1"), outcome("GSE2", partial=True)))
    conv.collect(records, store)
    return store, factory, records


def test_early_reviews_only_individually_complete_papers(tmp_path):
    store, factory, records = setup_papers(tmp_path)
    frontier = PublicationFrontier(records, factory.build_collector(), ["geo"], store)
    assert len(frontier.ready(frontier.studies)) == 1


def test_final_fails_closed_without_discovered_membership(tmp_path):
    store, factory, records = setup_papers(tmp_path)
    filterer = factory.build_filterer()
    rows = factory.build_collector().available_accession_metadata(records, ["geo"], store)
    texts = filterer.collect_publication_texts(rows, checkpoint_store=store)
    rows = filterer.accessions_with_publication_text_refs(rows, texts)
    model = Reviewer()
    retained, result = filterer.review_and_filter_publications(rows, texts, "fibrosis", "not_relevant",
        reviewer=model, checkpoint_store=store, prune_accessions=True)
    assert model.calls == []
    assert len(retained) == 2 and all("agentic_curator" not in v for v in result.values())
    assert not store.items("thematic_review")


def test_normal_collection_persists_all_links_and_final_reuses_only_matching_inputs(tmp_path, monkeypatch):
    from ThematicAtlases.runtime import review_metadata
    from ThematicAtlases.runtime.conversion_records import reference_scope
    store, factory, records = setup_papers(tmp_path)
    collector = factory.build_collector()
    wrapper = Mock()
    wrapper.collect_accessions.return_value = records
    monkeypatch.setattr(collector, "_epmc_wrapper", lambda: wrapper)
    collector.collect_jsons(query=["fibrosis"], metadata_repositories=["geo"], checkpoint_store=store,
                           collect_metadata=False)
    assert store.review_study_links(["1", "2"]) == {"1": {"geo:GSE1"}, "2": {"geo:GSE1", "geo:GSE2"}}
    filterer = factory.build_filterer()
    model = Reviewer()
    def final():
        with reference_scope(store):
            rows = collector.available_accession_metadata(records, ["geo"], store)
            texts = filterer.collect_publication_texts(rows, checkpoint_store=store)
            for text in texts.values():
                text["agentic_curator"] = {"judgement":"not relevant", "accessions_to_remove":["GSE2"]}
            rows = filterer.accessions_with_publication_text_refs(rows, texts)
            return filterer.review_and_filter_publications(rows, texts, "fibrosis", "not_relevant",
                reviewer=model, checkpoint_store=store, prune_accessions=True)
    retained, results = final()
    assert len(model.calls) == 1
    assert "agentic_curator" in results["1"] and results["2"]["review_deferred_reason"]
    assert "agentic_curator" not in results["2"] and any(r["datalink_id"]=="GSE2" for r in retained)
    assert store.get("thematic_review","direct:2") is None
    final()
    assert len(model.calls) == 1
    prior = store.get("metadata_conversion","geo:GSE2")["payload"]
    prior["outcome"]["completeness"] = "complete"
    store.put("metadata_conversion","geo:GSE2",1,"available",payload=prior)
    assert set(review_metadata.eligible_proofs(store, ["1","2"])) == {"1","2"}
    final()
    assert len(model.calls) == 2 and store.get("thematic_review","direct:2")["status"] == "available"


@pytest.mark.parametrize("state", ["pending", "no_data", "retryable_error", "terminal_error", "missing", "empty", "unresolved", "unsupported"])
def test_every_uncollected_link_blocks_paper_including_publication_variants(tmp_path, state):
    from ThematicAtlases.runtime import review_metadata
    store, factory, records = setup_papers(tmp_path)
    variant = {"source":"ALT", "epmc_id":"x", "pmid":"1"}
    key = {"unresolved":"GSM9","unsupported":"PXD123456"}.get(state,"GSE3")
    row = {"datalink_id":key,"publications":[variant]}
    if state == "unsupported":
        row.update(accession_repository="pride")
    if state == "unresolved":
        store.put("geo_resolution",key,0,"no_data",payload={})
    elif state == "empty":
        store.put("metadata_conversion","geo:GSE3",0,"available",payload={"outcome":{"completeness":"complete"},"packages":[]})
    elif state in {"pending","no_data","retryable_error","terminal_error"}:
        store.put("metadata_conversion","geo:GSE3",0,state,payload={})
    review_metadata.record_links(store, [*records, row], factory.build_collector(), ["geo"])
    assert not review_metadata.eligible_proofs(store, ["1", "2"])


def test_only_verified_exclusion_can_be_skipped_and_cannot_qualify_alone(tmp_path):
    from ThematicAtlases.runtime import review_metadata
    store, factory, records = setup_papers(tmp_path)
    records[1]["publications"].append({"source":"MED","epmc_id":"3","pmid":"3"})
    store.set_meta("required_sample_taxon",9606)
    review_metadata.record_links(store,records,factory.build_collector(),["geo"])
    assert set(review_metadata.eligible_proofs(store,["1","2","3"])) == {"1"}
    store.put("species_screen","geo:GSE2",0,"available",payload={
        "required_sample_taxon":9606,"policy":1,"source_sha256":"verified","disposition":"excluded"})
    assert set(review_metadata.eligible_proofs(store,["1","2","3"])) == {"1","2"}


def test_replacement_after_projection_blocks_reuse_and_submission(tmp_path):
    from ThematicAtlases.runtime import review_metadata
    from ThematicAtlases.runtime.conversion_records import reference_scope
    store, factory, records = setup_papers(tmp_path)
    collector = factory.build_collector()
    review_metadata.record_links(store, records, collector, ["geo"])
    model = Reviewer()
    reviewer = factory.build_reviewer()
    filterer = factory.build_filterer(reviewer)
    with reference_scope(store):
        rows = collector.available_accession_metadata(records, ["geo"], store)
        texts = filterer.collect_publication_texts(rows, checkpoint_store=store)
        ctx = reviewer.publication_review_contexts(filterer.accessions_with_publication_text_refs(rows,texts),complete_metadata=True)
    prior = store.get("metadata_conversion","geo:GSE1")["payload"]
    store.put("metadata_conversion","geo:GSE1",0,"available",payload=prior)
    assert reviewer.review_publication_texts(texts,ctx,"fibrosis",reviewer=model,checkpoint_store=store) == {}
    assert model.calls == []


def test_new_geo_mapping_unblocks_only_its_paper(tmp_path):
    store, factory, records = setup_papers(tmp_path)
    records.append({"datalink_id":"GSM9","publications":[records[0]["publications"][0]]})
    frontier = PublicationFrontier(records,factory.build_collector(),["geo"],store)
    assert not frontier.ready(frontier.studies)
    store.put("geo_resolution","GSM9",1,"available",payload={"gse_accession":"GSE1","gse_accessions":["GSE1"]})
    changed = frontier.refresh(store,{"geo:GSE1"})
    assert "geo:GSE1" in changed and frontier.ready(frontier.studies)=={"1"}


def test_strict_snapshot_records_only_admitted_reviews_and_preserves_both_studies(tmp_path):
    from ThematicAtlases.runtime import review_metadata
    from ThematicAtlases.runtime.review_snapshot import ReviewSnapshot
    store, factory, records = setup_papers(tmp_path)
    reviewer = factory.build_reviewer()
    filterer = factory.build_filterer(reviewer)
    collector = factory.build_collector()
    review_metadata.record_links(store, records, collector, ["geo"])
    rows = collector.available_accession_metadata(records,["geo"],store)
    texts = filterer.collect_publication_texts(rows,checkpoint_store=store)
    rows = filterer.accessions_with_publication_text_refs(rows,texts)
    snapshot = ReviewSnapshot(Mock(checkpoint_store=store,debug_snapshots=False))
    model = Reviewer()
    final_rows, final_text = filterer.review_and_filter_publications(rows,texts,"fibrosis","none",
        reviewer=model,checkpoint_store=store,review_snapshot=snapshot)
    assert list(final_text)==["1","2"] and len(model.calls)==1 and len(final_rows)==2
    with store._connection() as db:
        assert [r[0] for r in db.execute("select ref from review_publications")] == ["1"]
        assert db.execute("select count(*) from review_accessions").fetchone()[0]==2
    assert store.get_meta("review_snapshot_state")=="finished"


def test_independent_snapshot_cannot_admit_a_subset_of_a_papers_studies(tmp_path):
    from ThematicAtlases.runtime.trace import DevTraceWriter
    from ThematicAtlases.filterer.resume import TracePublicationReviewResumer
    from ThematicAtlases.runtime import review_metadata
    trace = DevTraceWriter(str(tmp_path), "strict", {"theme":"fibrosis","metadata_repositories":["geo"],"max_review_criteria":12})
    store, factory, records = setup_papers(trace.directory)
    collector = factory.build_collector()
    review_metadata.record_links(store, records, collector, ["geo"])
    model = Reviewer()
    resumer = TracePublicationReviewResumer(factory.build_reviewer(),
        collector_factory=factory.build_collector,filterer_factory=lambda **kwargs: factory.build_filterer(kwargs["publication_text_reviewer"]))
    result = resumer.resume(trace.directory,reviewer=model,snapshot_accessions=[records[0]],require_resolved_metadata=False,
        review_action_limit=10)
    assert set(result["publication_texts"])=={"1"} and len(model.calls)==1
    assert store.get("thematic_review","direct:2") is None
