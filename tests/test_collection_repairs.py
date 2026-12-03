import hashlib
from types import SimpleNamespace

from ThematicAtlases.runtime import collection_repairs
from ThematicAtlases.runtime.settled_review import inspect_paper
from test_settled_review_trial import trial_store


def test_one_exact_article_is_durable_and_shared_across_studies(tmp_path):
    from meta_standards_converter.runtime_contracts import get_resource_profile
    store, _, _ = trial_store(tmp_path)
    store.set_meta("collection_evidence_policy", 1)
    for n in (1, 2):
        key = f"GSE{n}"
        base = store.get("metadata_conversion", "geo:"+key)["payload"]["packages"][0]
        base["series"].update(iid=key, pubmed_id=["31167971"], pubmed_publication=[{
            "pubmed_id":"31167971","title":"Kidney","author_list":"A", "doi":"doi"}])
        op = dict(dataset=key,operation="publication_lookup",identifier_kind="pubmed_id",identifier="31167971",status="incomplete")
        store.put_conversion("geo:"+key,n,"available",packages=[base],fields={},outcome={
            "execution":"succeeded","validation":"valid","completeness":"complete","preparation":[op]})
    calls=[]
    def fetch(job):
        calls.append(job)
        return dict(provider="pubmed",identifier="31167971",values={"status":"published"},
                    paths={"status":"PubmedData/PublicationStatus"},source_sha256=hashlib.sha256(b"article").hexdigest())
    adapter=SimpleNamespace(profile=get_resource_profile("standard"),settings={},input_hash="repaired")
    assert not inspect_paper(store,"1").ready
    import pytest
    from unittest.mock import patch
    with patch.object(collection_repairs, '_replace', side_effect=KeyboardInterrupt()), pytest.raises(KeyboardInterrupt):
        collection_repairs.step(store,adapter,None,fetch=fetch)
    assert not inspect_paper(store,"1").ready
    assert collection_repairs.step(store,adapter,None,fetch=fetch)
    assert collection_repairs.step(store,adapter,None,fetch=fetch)
    assert not collection_repairs.step(store,adapter,None,fetch=fetch)
    assert len(calls)==1 and inspect_paper(store,"1").ready
    with store._connection() as db:
        assert db.execute("SELECT count(*) FROM checkpoint_attempt_history WHERE stage='metadata_conversion'").fetchone()[0]>=2
