import sqlite3
from types import SimpleNamespace

from ThematicAtlases.runtime import collection_evidence, collection_repairs
from test_settled_review_trial import trial_store
from meta_standards_converter.runtime_contracts import get_resource_profile


def test_replacing_package_preserves_unchanged_retry_and_terminal(monkeypatch):
    con=sqlite3.connect(':memory:')
    collection_evidence.tables(con)
    gaps=[dict(operation='publication_lookup',repairable=True,dataset='GSE1',sample='',identifier=str(i),missing=['status']) for i in range(3)]
    facts=dict(state='repairable',gaps=gaps)
    collection_evidence.record(con,'geo:GSE1','old',facts)
    con.execute("UPDATE collection_repair_jobs SET due=1900000000,reason='cooldown' WHERE json_extract(job,'$.identifier')='1'")
    con.execute("UPDATE collection_repair_jobs SET state='unresolved',reason='empty' WHERE json_extract(job,'$.identifier')='2'")
    facts['gaps']=gaps[1:]+[dict(gaps[0],missing=['doi'])]
    collection_evidence.record(con,'geo:GSE1','new',facts)
    assert con.execute("SELECT attempt,state,due,reason FROM collection_repair_jobs ORDER BY json_extract(job,'$.identifier')").fetchall()==[
        ('new','pending',0,None),('new','pending',1900000000,'cooldown'),('new','unresolved',0,'empty')]


def test_two_exact_repairs_one_replacement(tmp_path, monkeypatch):
    monkeypatch.setenv('TA_COLLECTION_REPAIR_BATCH','32')
    store,_,_=trial_store(tmp_path)
    store.set_meta('collection_evidence_policy',1)
    key='geo:GSE1'
    base=store.get('metadata_conversion',key)['payload']['packages'][0]
    pmids=['91','92']
    base['series'].update(iid='GSE1',pubmed_id=pmids,pubmed_publication=[dict(pubmed_id=i,title='Kidney',author_list='A',doi='x') for i in pmids])
    ops=[dict(dataset='GSE1',operation='publication_lookup',identifier_kind='pubmed_id',identifier=i,status='incomplete') for i in pmids]
    store.put_conversion(key,0,'available',packages=[base],fields={},outcome=dict(execution='succeeded',validation='valid',completeness='complete',preparation=ops))
    def history_count():
        with store._connection() as db:
            return db.execute("SELECT count(*) FROM checkpoint_attempt_history WHERE stage='metadata_conversion' AND item_key=?",(key,)).fetchone()[0]
    initial=history_count()
    def article(job):
        return dict(provider='pubmed',identifier=job['identifier'],values={'status':'published'},paths={'status':'PubmedData/PublicationStatus'},source_sha256='a'*64)
    adapter=SimpleNamespace(profile=get_resource_profile('standard'),settings={},input_hash='repaired')
    assert collection_repairs.step(store,adapter,None,study=key,fetch=article)
    saved=store.get('metadata_conversion',key)
    assert history_count()==initial+1 and len(saved['payload']['collection_repairs'])==2
    assert not collection_repairs.step(store,adapter,None,study=key,fetch=article)
