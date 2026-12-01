import time
from unittest.mock import Mock
import pytest
from meta_standards_converter.sources.insdc import file_report_request
from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime.metadata_recovery import metadata_retry_scope
from support.metadata_conversion import package


def partial(store, adapter, key='geo:GSE1', accession='SRX1', cooldown=0):
    name = key.split(':')[1]
    p = package(name)
    p['sample'] = [{'iid':'GSM1','sra_run':[{'run':'SRR1','experiment':accession,'fastq_files':[]}]},
                   {'iid':'GSM2','sra_run':[{'run':'SRR2','fastq_files':[]}]}]
    req = file_report_request(accession)
    issue = {'operation':'run_inventory','request':req,'reason':'provider_transport_failure','retry_at':cooldown,
             'error':{'provider':'ena','retry_category':'retryable','correlation_id':'c1'}}
    unrelated = {'code':'curation_missing','message':'other finding'}
    outcome = {'execution':'succeeded','validation':'valid','completeness':'partial','status':'partial',
               'diagnostics':[{'code':'source_partial','provider_issue':issue},unrelated],
               'preparation':[{'operation':'run_lookup','dataset':name,'entity_id':'GSM1','identifier':accession,'returned_runs':['SRR1']},
                              {'operation':'provider_issue_summary','unresolved':['c1'],'completeness':'complete','status':'complete'}]}
    return store.put_conversion(key,0,'available',packages=[p],fields={'settings':adapter.settings,'input_hash':adapter.input_hash},
                                outcome=outcome)


def resume(store,adapter,study='GSE1'):
    with metadata_retry_scope(store):
        return adapter.collect([{'datalink_id':study}],store)


def setup(tmp_path):
    store = CheckpointStore(tmp_path/'atlas_run.sqlite3')
    c = Mock()
    c.retry_ena_file_report.return_value = {'SRR1':[{'uri':'ftp://host/run.fq','md5':'a'*32,'bytes':'17',
                                                     'filename':'run.fq','role':'GENERATED_FILE','format':'fastq'}]}
    return store, c, MetadataConversionAdapter('geo',converter=c)


def test_repair_only_the_failed_request_and_second_resume_is_idle(tmp_path):
    store, c, adapter = setup(tmp_path)
    owner = partial(store,adapter)
    for _ in range(2):
        resume(store,adapter)
    c.convert.assert_not_called()
    assert c.retry_ena_file_report.call_count == 1
    assert c.retry_ena_file_report.call_args.args == (file_report_request('SRX1'),['SRR1'])
    saved = store.get('metadata_conversion','geo:GSE1')
    assert saved['storage_attempt'] != owner
    rows = saved['payload']['packages'][0]['sample']
    assert rows[0]['sra_run'][0]['fastq_files'][0]['md5'] == 'a'*32
    assert rows[1]['sra_run'][0]['fastq_files'] == []
    assert saved['payload']['outcome']['diagnostics'][1]['message'] == 'other finding'
    assert saved['payload']['outcome']['completeness'] == 'complete'
    with store._connection() as conn:
        from ThematicAtlases.runtime.conversion_blocks import read_conversion
        assert read_conversion(conn,owner)['outcome']['diagnostics'][0]['code'] == 'source_partial'


def test_interruption_reuses_received_evidence_and_rolls_back_partial_write(tmp_path,monkeypatch):
    from ThematicAtlases.runtime import conversion_blocks
    store,c,adapter = setup(tmp_path)
    old = partial(store,adapter)
    write = conversion_blocks.write_json
    def interrupt(db,attempt,stream,*args,**kwargs):
        if stream == 'layout':
            raise KeyboardInterrupt
        return write(db,attempt,stream,*args,**kwargs)
    with monkeypatch.context() as m:
        m.setattr(conversion_blocks,'write_json',interrupt)
        with pytest.raises(KeyboardInterrupt):
            resume(store,adapter)
    assert store.get('metadata_conversion','geo:GSE1',summary=True)['storage_attempt'] == old
    resume(store,adapter)
    c.convert.assert_not_called()
    assert c.retry_ena_file_report.call_count == 1


def test_ena_cooldown_defers_a_second_study(tmp_path):
    store,c,adapter = setup(tmp_path)
    partial(store,adapter,cooldown=time.time()+600)
    partial(store,adapter,'geo:GSE2','SRX2')
    resume(store,adapter,'GSE2')
    c.convert.assert_not_called()
    c.retry_ena_file_report.assert_not_called()


def test_saved_file_conflict_preserves_attempt_and_requires_review(tmp_path):
    from ThematicAtlases.runtime import conversion_blocks as blocks
    store,c,adapter = setup(tmp_path)
    attempt = partial(store,adapter)
    with store._connection() as db:
        payload = blocks.read_conversion(db,attempt)
    p = payload['packages'][0]
    p['sample'][0]['sra_run'][0]['fastq_files'] = [{'uri':'ftp://host/run.fq','md5':'b'*32}]
    original = store.put_conversion('geo:GSE1',0,'available',packages=[p],fields={'settings':adapter.settings,'input_hash':adapter.input_hash},outcome=payload['outcome'])
    for _ in range(2): resume(store,adapter)
    c.convert.assert_not_called()
    assert c.retry_ena_file_report.call_count == 1
    assert store.get('metadata_conversion','geo:GSE1',summary=True)['storage_attempt'] == original
    with store._connection() as db:
        assert db.execute('SELECT state FROM ena_file_requests WHERE origin=?',(original,)).fetchone()[0]=='review'


def test_unrelated_provider_failure_remains_partial_after_file_repair(tmp_path):
    store,c,adapter = setup(tmp_path)
    partial(store,adapter)
    item=store.get('metadata_conversion','geo:GSE1')['payload']
    outcome=item['outcome']
    outcome['preparation'][-1]['unresolved'].append('c2')
    unrelated={'code':'source_partial','provider_issue':{'operation':'lookup','reason':'provider_http_failure',
        'error':{'provider':'sra','correlation_id':'c2','retry_category':'retryable'}}}
    outcome['diagnostics'].append(unrelated)
    store.put_conversion('geo:GSE1',0,'available',packages=item['packages'],fields={'input_hash':adapter.input_hash,'settings':adapter.settings},outcome=outcome)
    resume(store,adapter)
    current=store.get('metadata_conversion','geo:GSE1')['payload']['outcome']
    assert current['completeness']=='partial' and unrelated in current['diagnostics']
    c.convert.assert_not_called()
