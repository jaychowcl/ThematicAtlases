from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime.review_usage import ReviewUsage, ReviewLimit, apply_review_retry, receipt_hash, reported_usage
import pytest

def test_four_invalid_generations_preserve_next_receipt_and_reasons(tmp_path,monkeypatch):
    store=CheckpointStore(tmp_path/'db')
    store.set_meta('pipeline_position',{'stage':'review'})
    store.put('thematic_review','direct:future',2,'terminal_error',payload={'value':'old'})
    prior=store.get('thematic_review','direct:future')
    store.set_meta('review_repair/direct:future',{'sha256':receipt_hash(prior['payload']),'attempt_count':prior['attempt_count']})
    monkeypatch.setenv('TA_REVIEW_FAILURE_LIMIT','4')
    ledger=ReviewUsage(store)
    for index,category in enumerate(('max_tokens','malformed_json','citation_mismatch','insufficient_evidence')):
        fields={'call_id':str(index),'publication_id':'paper','attempt':index%2+1}
        ledger.event('started',fields)
        ledger.event('received',{**fields,'usage':{'total_tokens':7},'finish_reason':'MAX_TOKENS' if index==0 else 'STOP'})
        ledger.event('validated',{**fields,'validation':'invalid','reason_code':category,'validation_reason':'bounded reason'})
    with pytest.raises(ReviewLimit,match='4 consecutive'):
        apply_review_retry(store,'direct:future',prior)
    assert store.get('thematic_review','direct:future')==prior
    usage=reported_usage(store)['review_model_usage']
    assert usage['observed_totals']['total_tokens']==28 and len(usage['calls'])==4
    assert usage['calls'][0]['finish_reason']=='MAX_TOKENS'
    assert usage['calls'][-1]['reason_code']=='insufficient_evidence'
