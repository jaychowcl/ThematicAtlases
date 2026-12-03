from ThematicAtlases.runtime import review_metadata
from test_settled_review_trial import trial_store


def test_incomplete_pubmed_cannot_pass_review_or_a_stale_proof(tmp_path):
    from ThematicAtlases.runtime import settled_review
    store, _, _ = trial_store(tmp_path)
    store.set_meta("collection_evidence_policy", 1)
    key = "geo:GSE1"
    package = {"series": {"iid": "GSE1", "pubmed_id": ["31167971"],
                          "pubmed_publication": [{"pubmed_id": "31167971", "title": "Kidney",
                                                  "doi": "10.1172/jci.insight.128886", "author_list": "A"}]}}
    op = {"operation": "publication_lookup", "dataset": "GSE1", "identifier_kind": "pubmed_id",
          "identifier": "31167971", "status": "incomplete"}
    outcome = {"execution": "succeeded", "validation": "valid", "completeness": "complete", "preparation": [op]}
    def save():
        store.put_conversion(key, 0, "available", packages=[package], fields={}, outcome=outcome)
    save()
    assert not settled_review.inspect_paper(store, "1").ready
    assert not review_metadata.complete_attempts(store, [key])
    package["series"]["pubmed_publication"][0]["status"] = "published"
    op["status"] = "complete"
    save()
    proof = settled_review.inspect_paper(store, "1")
    assert proof.ready
    package["series"]["pubmed_publication"][0].pop("status")
    save()
    import pytest
    with pytest.raises(settled_review.StaleEvidence):
        proof.check()
    assert not store.items("thematic_review")
