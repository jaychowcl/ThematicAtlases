from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime.review_metadata import POLICY
from ThematicAtlases.runtime.study_crossrefs import declared, project_records, verified
from ThematicAtlases.runtime.conversion_records import package_header, MINIML_CHECKPOINT_PAYLOAD_VERSION, MINIML_SCHEMA_VERSION
from support.metadata_conversion import package

def test_only_unique_provider_study_id_can_resolve_an_unsupported_link(tmp_path):
    store=CheckpointStore(tmp_path/'atlas_run.sqlite3')
    store.set_meta('review_metadata_policy',POLICY)
    def add(i):
        pkg=package('GSE'+str(i))
        pkg['series']['accession'].append({'database':'ENA','value':'ERP10'})
        pkg['series']['relation']=[{'type':'BioProject','target':'PRJNA2'}]
        store.put_conversion('geo:GSE'+str(i),i,'available',packages=[pkg],fields={'input_hash':'x',
                             'miniml_checkpoint_payload_version':MINIML_CHECKPOINT_PAYLOAD_VERSION,'miniml_schema_version':MINIML_SCHEMA_VERSION},
                             package_headers=[package_header(pkg)],outcome={'completeness':'complete'})
    add(1)
    original={'datalink_id':'ERP10','accession_repository':'insdc','metadata_repository':'insdc','metadata_status':'unsupported','publications':[]}
    assert verified(store,['insdc:ERP10','bioproject:PRJNA2'],['geo']) == {'insdc:ERP10':'geo:GSE1'}
    projected=project_records([original],store,['geo'])[0]
    assert projected['datalink_id']=='GSE1' and projected['original_datalinks'][0]['accession']=='ERP10'
    add(2)
    assert not verified(store,['insdc:ERP10'],['geo'])
    assert project_records([original],store,['geo'])[0]['metadata_status']=='unsupported'
