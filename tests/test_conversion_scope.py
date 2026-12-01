from unittest.mock import Mock

from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.runtime.metadata_recovery import metadata_retry_scope, resume_metadata_selection
from support.metadata_conversion import Converter, outcome


def test_mouse_exclusion_persists_across_two_resumes(tmp_path):
    store = CheckpointStore(tmp_path / "atlas_run.sqlite3")
    converter = Mock()
    decision = {"policy":1,"required_sample_taxon":9606,"disposition":"excluded",
                "source_sha256":"a"*64,"members":{"GSE1":{"packages":[{"samples":1}]}}}
    converter.screen_sample_taxon.return_value = decision, converter
    a = MetadataConversionAdapter("geo", converter=converter, required_sample_taxon=9606)
    record = {"datalink_id":"GSE1","publications":[{"pmid":"1"}]}
    for _ in range(2):
        with metadata_retry_scope(store):
            assert a.collect([record],store) == []
            assert a.collect([record],store,cached_only=True) == []
    assert converter.screen_sample_taxon.call_count == 1
    converter.convert.assert_not_called()
    assert store.get("species_screen","geo:GSE1")["payload"]["publications"] == [{"pmid":"1"}]
    assert resume_metadata_selection(store,{}) == ({},[])


def test_trace_compatibility_requires_same_attempt_settings_and_target(tmp_path):
    from ThematicAtlases.runtime.conversion_scope import attest_saved, compatible
    store = CheckpointStore(tmp_path / "atlas_run.sqlite3")
    c = Converter(outcome("GSE1"))
    a = MetadataConversionAdapter("geo",converter=c)
    record = {"datalink_id":"GSE1"}
    a.collect([record],store)
    saved = store.get("metadata_conversion","geo:GSE1",summary=True)
    import hashlib, json
    settings = {**a.settings, "msc":{"version":"candidate","source_sha256":"b"*64}}
    target = hashlib.sha256(json.dumps(settings,sort_keys=True).encode()).hexdigest()
    assert not compatible(store,"geo:GSE1",saved,target)
    attest_saved(store,"geo:GSE1",saved, a.settings, settings)
    assert compatible(store,"geo:GSE1",saved,target)
    assert not compatible(store,"geo:GSE1",{**saved,"storage_attempt":"different"},target)
    assert not compatible(store,"geo:GSE1",saved,"other")
