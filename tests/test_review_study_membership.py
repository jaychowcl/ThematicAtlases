from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime import review_metadata
from ThematicAtlases.integrations.geo import GEOWrapper


def test_platforms_remain_provenance_and_never_admit_a_paper_alone(tmp_path, monkeypatch):
    store = CheckpointStore(tmp_path/'trace.db')
    store.replace_review_study_links({'a':{'geo:GPL12','geo:GSE1'}, 'b':{'geo:GPL12'}})
    monkeypatch.setattr(review_metadata, 'complete_attempts', lambda s,k:{'geo:GSE1':'one'})
    assert review_metadata.eligible_proofs(store, ['a','b']) == {'a':{'geo:GSE1':'one'}}
    assert 'geo:GPL12' in store.review_study_links(['a'])['a']


def test_all_verified_gsm_series_required_and_canonical_order(tmp_path, monkeypatch):
    store = CheckpointStore(tmp_path/'trace.db')
    geo = GEOWrapper()
    monkeypatch.setattr(geo,'_search', lambda accession:['1'])
    monkeypatch.setattr(geo,'_summary', lambda uids:{'result':{'uids':['1'],'1':{'accession':'GSM1','gse':'21;12;21'}}})
    store.set_meta('review_metadata_policy',review_metadata.POLICY)
    store.replace_review_study_links({'p':{'geo:GSM1'}})
    store.put('geo_resolution','GSM1',0,'available',payload={'gse_accession':'GSE21'})
    monkeypatch.setattr(review_metadata,'complete_attempts',lambda s,k:{'geo:GSE21':'ok'})
    assert review_metadata.eligible_proofs(store,['p']) == {}
    rows=geo._resolve_records([dict(datalink_id='GSM1',publications=[])],store)
    assert [r['datalink_id'] for r in rows] == ['GSE21','GSE12']
    assert store.get('geo_resolution','GSM1')['payload']['gse_accessions'] == ['GSE21','GSE12']
    assert geo.get_gse('GSM1') == 'GSE21'
    assert review_metadata.eligible_proofs(store,['p']) == {}
    monkeypatch.setattr(review_metadata,'complete_attempts',lambda s,k:{key:'ok' for key in k if key.startswith('geo:GSE')})
    assert set(review_metadata.eligible_proofs(store,['p'])['p'])=={'geo:GSE21','geo:GSE12'}


def test_preprint_retry_with_saved_abstract_waits_without_another_receipt(tmp_path,monkeypatch):
    from ThematicAtlases.integrations.europe_pmc import EuropePMCWrapper, PUBLICATION_TEXT_CONTRACT_VERSION
    import time
    store=CheckpointStore(tmp_path/'trace.db')
    pub=dict(source='PPR',epmc_id='1',doi='10.1101/one',title='one',text='study abstract',text_source='abstractText')
    store.put('publication_text','PPR:1',0,'retryable_error',payload=dict(contract_version=PUBLICATION_TEXT_CONTRACT_VERSION,
        publication=pub, next_retry_at=time.time()+1000, records=[], extraction_complete=True, extraction_enabled=True))
    wrapper=EuropePMCWrapper()
    monkeypatch.setattr(wrapper,'_preprint_full_text',lambda *a, **kw: (_ for _ in ()).throw(AssertionError('not due')))
    before=store.get('publication_text','PPR:1')['attempt_count']
    assert wrapper.collect_publication_texts([pub],store)[0]['text']==pub['text']
    assert store.get('publication_text','PPR:1')['attempt_count']==before
