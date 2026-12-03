import threading
from ThematicAtlases.integrations import study_scheduling
from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from meta_standards_converter.metadata.species import fingerprint
from support.metadata_conversion import outcome


def test_unscreened_pair_uses_prepared_converters_once_and_preserves_order(tmp_path,monkeypatch):
    for key,value in {'TA_RUNNER_MODE':'overlap','TA_METADATA_WORKERS':'2','SCIENTIFIC_PROVIDER_SHARED_LIMITS':'atlas'}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.setattr(study_scheduling,'memory_headroom',lambda:32*2**30)
    store=CheckpointStore(tmp_path/'atlas_run.sqlite3')
    screens,active=[],[]
    barrier=threading.Barrier(2,timeout=1)
    class Worker:
        def screen_sample_taxon(self,acc,taxon,**kwargs):
            screens.append(acc)
            members={acc:{'packages':[dict(samples=10,complete=True,source_sha256='a'*64)],'links':[]}}
            self.prepared=acc
            return dict(policy=1,required_sample_taxon=taxon,disposition='continue',members=members,source_sha256=fingerprint(members)),self
        def convert(self,acc,**kwargs):
            assert self.prepared==acc
            active.append(acc)
            barrier.wait()
            return outcome(acc)
        def metrics(self): return {}
    adapter=MetadataConversionAdapter('geo',converter=Worker(),worker_factory=Worker,required_sample_taxon=9606)
    rows=[dict(datalink_id=k,_atlas_prefetch_ordinal=i) for i,k in enumerate(('GSE2','GSE1'))]
    result=adapter.collect(rows,store)
    assert [r['datalink_id'] for r in result]==['GSE2','GSE1']
    assert sorted(active)==['GSE1','GSE2'] and screens==['GSE2','GSE1']
    assert all(store.get('metadata_conversion','geo:'+r['datalink_id'])['status']=='available' for r in rows)


def test_one_archive_ahead_observes_lock_cooldown_and_order(tmp_path,monkeypatch):
    from ThematicAtlases.integrations.study_scheduling import prefetch_geo
    from meta_standards_converter.sources.geo import GEOWebFetcher
    monkeypatch.setenv('MSC_GEO_ARCHIVE_CACHE',str(tmp_path/'cache'))
    monkeypatch.setenv('SCIENTIFIC_PROVIDER_SHARED_LIMITS','atlas')
    monkeypatch.setattr(study_scheduling,'memory_headroom',lambda:24*2**30)
    store=CheckpointStore(tmp_path/'atlas_run.sqlite3')
    started=threading.Event(); proceed=threading.Event(); operations=[]
    def fetch(fetcher, accession, *, parser_limit):
        assert accession=='GSE2' and parser_limit<=16*2**20
        started.set()
        assert proceed.wait(2)
    monkeypatch.setattr(GEOWebFetcher,'fetch_gse_root',fetch)
    class Collector:
        def collect_accession_metadata(self,jsons,**kwargs):
            if jsons[0]['datalink_id']=='GSE1':
                assert started.wait(2)
                proceed.set()
            operations.append(jsons[0]['datalink_id'])
    rows=[dict(datalink_id=k) for k in ('GSE1','GSE2')]
    prefetch_geo(rows,store,Collector(),lambda:False)
    assert operations==['GSE1','GSE2']
    # A saved failure's own conditional retry is authoritative.
    store.set_meta('geo_parse_source/GSE2',{'source':{'etag':'ex'}})
    from unittest.mock import Mock
    duplicate=Mock()
    monkeypatch.setattr(GEOWebFetcher,'fetch_gse_root',duplicate)
    prefetch_geo(rows,store,Collector(),lambda:False)
    duplicate.assert_not_called()
    assert operations==['GSE1','GSE2','GSE1','GSE2']
