import pytest
from ThematicAtlases.runtime.checkpoint import CheckpointStore


def test_usage_is_durable_and_deduplicated_across_resume(tmp_path, monkeypatch):
    from ThematicAtlases.runtime.review_usage import ReviewUsage, ReviewLimit
    store = CheckpointStore(tmp_path/'trace/atlas_run.sqlite3')
    monkeypatch.setenv('TA_REVIEW_TOKEN_LIMIT', '12')
    record = ReviewUsage(store)
    fields = dict(call_id='one', stage='thematic_review', publication_id='p', model='m')
    record.event('started',fields)
    final = {**fields,'usage':{'input_tokens':8,'output_tokens':2,'thinking_tokens':2,'total_tokens':12},
             'provider_call_id':'vertex-1'}
    record.event('received',final)
    record.event('validated',{**fields,'validation':'accepted','attempt':2})
    record.event('received',final)
    restarted = ReviewUsage(store)
    with pytest.raises(ReviewLimit):
        restarted.event('started',{**fields,'call_id':'two'})
    with store._connection() as db:
        assert db.execute('select count(*),sum(total_tokens),validation,attempt from review_model_calls').fetchone()[:] == (1,12,'accepted',2)


def test_consecutive_rejected_generation_limit(tmp_path, monkeypatch):
    from ThematicAtlases.runtime.review_usage import ReviewUsage, ReviewLimit
    store=CheckpointStore(tmp_path/'trace/atlas_run.sqlite3')
    monkeypatch.setenv('TA_REVIEW_FAILURE_LIMIT','2')
    record=ReviewUsage(store)
    for call in ('one','two'):
        fields=dict(call_id=call, publication_id='p')
        record.event('started',fields)
        record.event('validated',{**fields,'validation':'invalid','attempt':1})
    with pytest.raises(ReviewLimit):
        record.event('started',{'call_id':'three'})


def test_only_the_selected_terminal_attempt_is_reopened_during_final_review(tmp_path):
    from ThematicAtlases.runtime.review_usage import apply_review_retry
    import hashlib, json
    store = CheckpointStore(tmp_path / 'db.sqlite')
    key = 'direct:pmid:1'
    payload = {'input_hash':'old','review':{'review_status':'failed'}}
    store.put('thematic_review',key,0,'terminal_error',payload=payload)
    prior = store.get('thematic_review',key)
    signature = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    store.set_meta('review_repair/'+key, {'sha256':signature,'attempt_count':prior['attempt_count']})
    store.set_meta('pipeline_position',{'stage':'metadata','early_review':True})
    assert not apply_review_retry(store,key,prior)
    store.set_meta('pipeline_position',{'stage':'review','early_review':False})
    assert apply_review_retry(store,key,prior)
    assert store.get('thematic_review',key)['status'] == 'retryable_error'
    store.put('thematic_review',key,0,'terminal_error',payload=payload)
    assert not apply_review_retry(store,key,store.get('thematic_review',key))


def test_real_model_boundary_joins_provider_usage_and_validation_to_each_paper(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from agentic_curator.llm.client import LLM
    from agentic_curator.llm.structured_response import generate_structured_response
    from ThematicAtlases.runtime.review_usage import account_review
    from meta_standards_converter.helpers.request_helper import HostRequestGate
    store = CheckpointStore(tmp_path/'trace/atlas_run.sqlite3')
    outputs = iter(('broken','{"accepted":true}'))
    platform = SimpleNamespace(model='gemini-2.5-flash')
    def reply(*args, **kwargs):
        return {'text':next(outputs),'provider':'gemini_enterprise','model':platform.model,'citations':[],
                'provider_call_id':'response-id','usage':{'total_tokens':14,'input_tokens':10,'output_tokens':4}}
    platform.generate_response_with_metadata = reply
    monkeypatch.setattr(LLM, '_create_platform', staticmethod(lambda *args, **kwargs:platform))
    client = LLM(host_gate=HostRequestGate(tmp_path/'gate'))
    with account_review(store,'MED:7'):
        result, attempts = generate_structured_response(
            generate=lambda p:client.generate_response(p,call_name='thematic_direct_review'),
            prompt='review',validate=lambda x:x)
    assert result['accepted'] and len(attempts) == 2
    with store._connection() as db:
        rows = list(db.execute('SELECT publication_id,operation,attempt,provider_call_id,total_tokens,validation FROM review_model_calls ORDER BY rowid'))
    assert [tuple(r) for r in rows] == [('MED:7','thematic_direct_review',1,'response-id',14,'invalid'),
                                        ('MED:7','thematic_direct_review',2,'response-id',14,'accepted')]


def test_revalidated_decision_binds_the_prior_receipt_and_current_full_input(tmp_path):
    from ThematicAtlases.runtime.review_usage import attested_decision, receipt_hash
    store = CheckpointStore(tmp_path/'trace/atlas_run.sqlite3')
    old = {'review':{'review_status':'completed'},'input_hash':'old','reviewer_identity':{'model':'prior'},'text_ref':{'sha256':'a'}}
    store.put('thematic_review','direct:p',0,'available',payload=old)
    row = store.get('thematic_review','direct:p')
    store.set_meta('pipeline_position',{'stage':'review'})
    store.set_meta('review_reuse/direct:p',{'prior_sha256':receipt_hash(old),'target_input_hash':'current'})
    actual = attested_decision(store,'direct:p',row,'current',old['text_ref'],{'model':'now'})
    assert actual['revalidated_from']['input_hash']=='old' and actual['review_input_hash']=='current'
    assert not attested_decision(store,'direct:p',row,'changed',old['text_ref'],{})
    assert not attested_decision(store,'direct:p',row,'current',{'sha256':'b'},{})
    assert not attested_decision(store,'direct:p',{**row,'status':'terminal_error'},'current',old['text_ref'],{})
