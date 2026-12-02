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


def test_verified_old_block_alias_is_read_without_expanding_the_family(tmp_path, monkeypatch):
    from ThematicAtlases.runtime import conversion_blocks as blocks
    store = CheckpointStore(tmp_path / "atlas_run.sqlite3")
    store.set_meta("review_metadata_policy", POLICY)
    pkg = package("GSE42")
    pkg["series"]["accession"].append({"database":"ENA", "value":"ERP42"})
    fields = {"miniml_checkpoint_payload_version": MINIML_CHECKPOINT_PAYLOAD_VERSION,
              "miniml_schema_version": MINIML_SCHEMA_VERSION}
    store.put_conversion("geo:GSE42", 0, "available", packages=[pkg], fields=fields,
                         outcome={"completeness":"complete","execution":"succeeded","validation":"valid"})
    original = blocks.read_json
    def read(db, attempt, stream):
        assert not stream.startswith("package/"), "Old family was expanded to index a study alias"
        return original(db, attempt, stream)
    monkeypatch.setattr(blocks, "read_json", read)
    assert verified(store, ["insdc:ERP42"], ["geo"]) == {"insdc:ERP42":"geo:GSE42"}
