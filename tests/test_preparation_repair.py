from unittest.mock import Mock
from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime.metadata_recovery import metadata_retry_scope
from ThematicAtlases.runtime.conversion_records import MINIML_CHECKPOINT_PAYLOAD_VERSION, MINIML_SCHEMA_VERSION
from support.metadata_conversion import package

def test_retryable_sample_refresh_is_applied_once_and_keeps_unrelated_partial(tmp_path):
    store=CheckpointStore(tmp_path/'atlas_run.sqlite3')
    converter=Mock()
    adapter=MetadataConversionAdapter('geo',converter=converter)
    p=package('GSE1')
    p['sample']=[{'iid':'GSM1','sra_accession':['SRX1']}]
    error={'provider':'sra','correlation_id':'abc','retry_category':'retryable','error_type':'TimeoutError'}
    issue={'error':error,'operation':'run_inventory','reason':'provider_transport_failure'}
    op={'dataset':'GSE1','entity_id':'GSM1','status':'failed','operation':'run_lookup','identifier_kind':'accession',
        'identifier':'SRX1','correlation_id':'abc'}
    outcome={'validation':'valid','execution':'succeeded','completeness':'partial','status':'partial',
             'diagnostics':[{'code':'source_partial','provider_issue':issue,'correlation_id':'abc'}],
             'preparation':[op,{'operation':'study_expansion','status':'failed','target':'GSE2','dataset':'GSE1'}]}
    old=store.put_conversion('geo:GSE1',0,'available',packages=[p],fields={'input_hash':adapter.input_hash,
            'settings':adapter.settings,'miniml_schema_version':MINIML_SCHEMA_VERSION,
            'miniml_checkpoint_payload_version':MINIML_CHECKPOINT_PAYLOAD_VERSION},outcome=outcome)
    converter.retry_preparation_operation.return_value={'runs':[{'run':'SRR1','experiment':'SRX1','study':'SRP1',
        'library_strategy':'RNA-Seq','library_source':'TRANSCRIPTOMIC','library_selection':'cDNA','library_layout':'SINGLE',
        'instrument_model':'Illumina','fastq_files':[{'uri':'ftp://host/SRR1.fastq','filename':'SRR1.fastq'}]}]}
    for _ in range(2):
        with metadata_retry_scope(store):
            adapter.collect([{'datalink_id':'GSE1','publications':[]}],store)
    new=store.get('metadata_conversion','geo:GSE1')
    assert new['storage_attempt']!=old
    assert new['payload']['outcome']['completeness']=='partial'
    assert new['payload']['packages'][0]['sample'][0]['sra_run'][0]['run']=='SRR1'
    assert new['payload']['outcome']['preparation'][0]['status']=='complete'
    converter.convert.assert_not_called()
    assert converter.retry_preparation_operation.call_count==1
