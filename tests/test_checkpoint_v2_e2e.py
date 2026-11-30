"""Offline acceptance with real TA stages and controlled remote boundaries."""
from pathlib import Path
import json
import pytest
from ThematicAtlases.runtime.views import CheckpointViews
from support.metadata_conversion import outcome

from support.checkpoint_workflow import components


@pytest.mark.parametrize('review_first,partial,empty',[(False,False,False),(True,False,False),(False,True,False),(False,False,True)])
def test_resume_without_debug_snapshots_reuses_completed_work(tmp_path,review_first,partial,empty):
    atlas,epmc,converter,reviewer,harmonizer=components(partial=partial,empty=empty)
    original=atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        review_before_metadata=review_first, dev_trace=True,dev_out_dir=str(tmp_path))
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    assert not (directory/'01_collected_accessions.json').exists()
    calls=(list(epmc.calls),len(converter.calls),reviewer.calls,harmonizer.calls)
    resumed=atlas.resume(dev_out_dir=str(tmp_path),run_id=directory.name)
    assert (epmc.calls,len(converter.calls),reviewer.calls,harmonizer.calls)==calls
    assert resumed['datasets']==original['datasets']
    assert resumed['publications']==original['publications']
    assert resumed['run']['status']==('partial' if partial else 'complete')
    assert len(CheckpointViews.from_directory(directory).metadata())==(0 if empty else 1)


def test_interrupted_publication_reuses_completed_stages(tmp_path,monkeypatch):
    atlas,epmc,converter,reviewer,harmonizer=components()
    original_write = __import__('ThematicAtlases.runtime.trace',fromlist=['DevTraceWriter']).DevTraceWriter.write
    from ThematicAtlases.runtime.trace import DevTraceWriter
    def interrupt(self,name,value):
        if name=='06_final_atlas.json': raise KeyboardInterrupt()
        return original_write(self,name,value)
    monkeypatch.setattr(DevTraceWriter,'write',interrupt)
    with pytest.raises(KeyboardInterrupt):
        atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
            dev_trace=True,dev_out_dir=str(tmp_path))
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    calls=(list(epmc.calls),len(converter.calls),reviewer.calls,harmonizer.calls)
    monkeypatch.setattr(DevTraceWriter,'write',original_write)
    result=atlas.resume(dev_out_dir=str(tmp_path),run_id=directory.name)
    assert (epmc.calls,len(converter.calls),reviewer.calls,harmonizer.calls)==calls
    assert result['run']['status']=='complete'


@pytest.mark.parametrize('root_name',['trace','runs'])
def test_create_and_worker_resolve_the_same_run_and_combined_text_boundary(tmp_path,root_name):
    from ThematicAtlases.cli.atlas import main
    from ThematicAtlases.stage_worker import TraceStageWorker
    atlas,epmc,*_=components()
    root=tmp_path/root_name
    atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        dev_trace=True,dev_out_dir=str(root),stop_after='datalinks')
    directory=next(p for p in root.iterdir() if (p/"00_run_manifest.json").is_file())
    worker=TraceStageWorker(epmc_wrapper_factory=lambda:epmc)
    args=['worker-snapshot','--dev-out-dir',str(root),'--run-id',directory.name,'--stage','text']
    assert main(args,worker_factory=lambda:worker)==0
    saved=CheckpointViews.from_directory(directory).store.get('publication_text','MED:1')
    assert saved['payload']['extraction_complete']
    assert saved['payload']['records'][0]['datalink_id']=='GSE1'
    calls=list(epmc.calls)
    assert main(args,worker_factory=lambda:worker)==0
    assert epmc.calls==calls


@pytest.mark.parametrize('pause',['publication-text','fulltext-accessions'])
def test_text_pause_names_have_the_same_completed_boundary(tmp_path,pause):
    atlas,epmc,*_=components()
    atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        dev_trace=True,dev_out_dir=str(tmp_path),stop_after=pause)
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    view=CheckpointViews.from_directory(directory)
    assert view.store.get_meta('pipeline_position')['stage']=='publication-text'
    assert view.store.get('publication_text','MED:1')['payload']['extraction_complete']
    assert not view.store.items('fulltext_accession_discovery')


def test_metadata_fork_and_independent_continuation_use_sqlite(tmp_path):
    atlas,epmc,converter,*_=components()
    atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        dev_trace=True,dev_out_dir=str(tmp_path),stop_after='metadata')
    source=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    from support.checkpoint_files import file_hashes
    before=file_hashes(source)
    fork=atlas.fork_run(dev_out_dir=str(tmp_path),run_id=source.name,new_run_id='fork',overrides={'theme':'new theme'})
    assert {name: file_hashes(source)[name] for name in before} == before
    assert not (fork/'01_collected_accessions.json').exists()
    assert CheckpointViews.from_directory(fork).metadata()[0]['datalink_id']=='GSE1'
    independent=atlas._collector.resume_metadata(str(fork))
    assert independent['accessions'][0]['metadata_status']=='available'
    assert len(converter.calls)==1
    resumed=atlas.resume(dev_out_dir=str(tmp_path),run_id='fork')
    assert resumed['datasets'][0]['dataset_id']=='GSE1'
    assert len(converter.calls)==1


def test_disabled_extraction_does_not_block_review_frontier(tmp_path):
    from ThematicAtlases.runtime.trace import DevTraceWriter
    from ThematicAtlases.stage_worker import TraceStageWorker
    trace=DevTraceWriter(str(tmp_path),'run',{'scrape_fulltext_accessions':False})
    store=trace.checkpoint_store
    publication={'source':'MED','epmc_id':'1','pmid':'1'}
    store.put('pubmed_gds_links','1',0,'no_data',payload={'target_uids':[]})
    assert TraceStageWorker._review_discovery_terminal(store,publication)


def test_empty_search_pause_resume_does_not_repeat_search(tmp_path):
    atlas,epmc,*_=components(empty=True)
    atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        dev_trace=True,dev_out_dir=str(tmp_path),stop_after='query-results')
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    atlas.resume(dev_out_dir=str(tmp_path),run_id=directory.name)
    assert epmc.calls==['search']


@pytest.mark.parametrize('review_first',[False,True])
def test_reconstructed_filtering_and_pruning_match_uninterrupted_execution(tmp_path,review_first):
    atlas,epmc,converter,reviewer,_=components()
    epmc._full_text_xml=lambda epmc_id:'<article><body><p>Fibrosis GSE1 and GSE2</p></body></article>'
    converter.outcomes=iter([outcome('GSE1'),outcome('GSE2')])
    original_review=reviewer.review_relevancy
    reviewer.review_relevancy=lambda **kw:{**original_review(**kw),
        'accessions_to_remove':[{'accession':'GSE2','reason':'out of scope','confidence':'high'}]}
    original=atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        review_filter='not_relevant',prune_accessions=True,review_before_metadata=review_first,
        dev_trace=True,dev_out_dir=str(tmp_path))
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    view=CheckpointViews.from_directory(directory)
    datasets,details=view.harmonization()
    assert [r['datalink_id'] for r in datasets['accessions']]==['GSE1']
    assert datasets['accessions'][0]['ontology_harmonization_run_status']=='completed'
    assert datasets['accessions'][0]['accession_metadata']==original['datasets'][0]['metadata']
    calls=(len(converter.calls),reviewer.calls)
    resumed=atlas.resume(dev_out_dir=str(tmp_path),run_id=directory.name)
    assert resumed['datasets']==original['datasets']
    assert (len(converter.calls),reviewer.calls)==calls
    assert len(converter.calls)==(1 if review_first else 2)


def test_trace_reading_benchmarks_use_sqlite_without_stage_json(tmp_path):
    atlas,*_=components()
    atlas.create_atlas(query=['fibrosis'],theme='fibrosis',generate_queries=False,
        dev_trace=True,dev_out_dir=str(tmp_path))
    directory=next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    from benchmark_ThematicAtlases.benchmark_fibrosis_meta_pubs_recall.benchmark_fibrosis_meta_pubs_recall import _load_trace
    from benchmark_ThematicAtlases.benchmark_fibrosis_meta_pubs_query_recall.benchmark_fibrosis_meta_pubs_query_recall import _load_query_snapshot
    result,source=_load_trace(directory)
    assert result['accessions'][0]['datalink_id']=='GSE1'
    assert source['artifact'].endswith('atlas_run.sqlite3')
    assert _load_query_snapshot(directory)['publications'][0]['pmid']=='1'


@pytest.mark.parametrize('scenario', ['default', 'review_first', 'partial', 'empty', 'interrupted_publication'])
def test_checkpoint_v2_golden_offline_workflows(tmp_path, monkeypatch, scenario):
    golden = json.loads((Path(__file__).parent/'fixtures/contracts/checkpoint-v2-atlas-1_2-workflows.json').read_text())
    expected = golden['scenarios'][scenario]
    atlas, epmc, converter, reviewer, harmonizer = components(
        partial=scenario == 'partial', empty=scenario == 'empty')
    options = dict(query=['fibrosis'], theme='fibrosis', generate_queries=False,
                   review_before_metadata=scenario == 'review_first',
                   dev_trace=True, dev_out_dir=str(tmp_path))
    from ThematicAtlases.runtime.trace import DevTraceWriter
    original_write = DevTraceWriter.write
    if scenario == 'interrupted_publication':
        def interrupt(self, name, value):
            if name == '06_final_atlas.json':
                raise KeyboardInterrupt()
            return original_write(self, name, value)
        monkeypatch.setattr(DevTraceWriter, 'write', interrupt)
        with pytest.raises(KeyboardInterrupt):
            atlas.create_atlas(**options)
        monkeypatch.setattr(DevTraceWriter, 'write', original_write)
    else:
        atlas.create_atlas(**options)
    directory = next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    result = atlas.resume(dev_out_dir=str(tmp_path), run_id=directory.name)
    actual = {
        'document': {key: result[key] for key in ('datasets', 'publications')},
        'status': result['run']['status'],
        'calls': {'epmc': epmc.calls, 'conversion': len(converter.calls),
                  'review': reviewer.calls, 'harmonization': harmonizer.calls},
        'items': {stage: sorted(item['status'] for item in CheckpointViews.from_directory(directory).store.items(stage))
                  for stage in expected['items']},
    }
    assert actual == {**expected, 'document': golden['documents'][expected['document']]}


@pytest.mark.parametrize('overrides', [{'max_review_criteria': 5}, {'review_strategy': 'direct', 'prune_accessions': False}, {'theme': 'new', 'max_review_criteria': 7}])
def test_fork_resume_normalizes_configuration_and_preserves_source(tmp_path, overrides):
    from support.checkpoint_files import file_hashes
    atlas, epmc, converter, reviewer, _ = components()
    atlas.create_atlas(query=['fibrosis'], theme='fibrosis', generate_queries=False,
        dev_trace=True, dev_out_dir=str(tmp_path), stop_after='metadata')
    source = next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    before = file_hashes(source)
    reviewer.max_criteria = overrides.get('max_review_criteria', 12)
    fork = atlas.fork_run(dev_out_dir=str(tmp_path), run_id=source.name, new_run_id='fork', overrides=overrides)
    result = atlas.resume(dev_out_dir=str(tmp_path), run_id=fork.name)
    assert result['datasets'][0]['dataset_id'] == 'GSE1'
    assert len(converter.calls) == 1
    assert {k: file_hashes(source)[k] for k in before} == before


@pytest.mark.parametrize('legacy_truncated_page', [False, True])
def test_public_amend_resume_searches_active_queries_and_reuses_complete_pages(tmp_path, legacy_truncated_page):
    atlas, epmc, *_ = components()
    searches = []
    def search(query, cursor):
        searches.append((query, cursor))
        ids = {'one': ['1', '2', '3'], 'two': ['4', '5']}[query]
        selected = ids[:2] if cursor == '*' else ids[2:]
        return {'hitCount': len(ids), 'nextCursorMark': 'next' if len(ids) > 2 and cursor == '*' else None,
            'resultList': {'result': [{'id': i, 'source': 'MED', 'pmid': i, 'pmcid': 'PMC'+i, 'isOpenAccess': 'Y', 'title': 'Fibrosis', 'abstractText': 'GSE1'} for i in selected]}}
    epmc._search = search
    atlas.create_atlas(query=['one'], max_publications_per_query=[1], theme='fibrosis', generate_queries=False,
                      dev_trace=True, dev_out_dir=str(tmp_path))
    directory = next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    if legacy_truncated_page:
        from ThematicAtlases.runtime.checkpoint import CheckpointStore
        store = CheckpointStore(directory/'atlas_run.sqlite3')
        page = store.items('search_pages')[0]
        payload = {**page['payload'], 'publications': page['payload']['publications'][:1]}
        payload.pop('complete_page')
        store.put('search_pages', page['key'], page['ordinal'], 'available', payload=payload)
    def amend(queries, caps, expected):
        atlas.amend_queries(dev_out_dir=str(tmp_path), run_id=directory.name, queries=queries, max_publications_per_query=caps)
        atlas.resume(dev_out_dir=str(tmp_path), run_id=directory.name)
        assert [p['pmid'] for p in CheckpointViews.from_directory(directory).publications()] == expected
    amend(['one', 'two'], [3, 2], ['1', '2', '3', '4', '5'])
    expected_searches = [('one', '*')] * (2 if legacy_truncated_page else 1) + [('one', 'next'), ('two', '*')]
    assert searches == expected_searches
    amend(['two'], [1], ['4'])
    assert searches == expected_searches
    amend(['one'], [2], ['1', '2'])
    assert searches == expected_searches
    amend(['one', 'two'], [3, 2], ['1', '2', '3', '4', '5'])
    assert searches == expected_searches


def test_amend_resume_recovers_interrupted_manifest_write(tmp_path, monkeypatch):
    from ThematicAtlases.runtime.trace import DevTraceWriter
    atlas, epmc, *_ = components()
    atlas.create_atlas(query=['old'], theme='fibrosis', generate_queries=False,
        dev_trace=True, dev_out_dir=str(tmp_path))
    directory = next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    original_write = DevTraceWriter.write
    def interrupt(self, name, value):
        if self.directory == directory and name == '00_run_manifest.json':
            raise KeyboardInterrupt()
        return original_write(self, name, value)
    monkeypatch.setattr(DevTraceWriter, 'write', interrupt)
    with pytest.raises(KeyboardInterrupt):
        atlas.amend_queries(dev_out_dir=str(tmp_path), run_id=directory.name, queries=['new'], max_publications_per_query=[1])
    monkeypatch.setattr(DevTraceWriter, 'write', original_write)
    atlas.resume(dev_out_dir=str(tmp_path), run_id=directory.name)
    assert CheckpointViews.from_directory(directory).resolved_queries() == ['new']
    assert len(CheckpointViews.from_directory(directory).publications()) == 1


def test_fork_legacy_fingerprint_preserves_manifest_criteria_cap(tmp_path):
    from ThematicAtlases.runtime.checkpoint import CheckpointStore
    atlas, _, _, reviewer, _ = components()
    reviewer.max_criteria = 5
    atlas.create_atlas(query=['fibrosis'], theme='fibrosis', generate_queries=False,
        max_review_criteria=5, dev_trace=True, dev_out_dir=str(tmp_path), stop_after='metadata')
    source = next(p for p in tmp_path.iterdir() if (p/'00_run_manifest.json').is_file())
    store = CheckpointStore(source/'atlas_run.sqlite3')
    config = store.get_meta('run_fingerprint')['configuration']
    config.pop('max_review_criteria')
    store.amend_fingerprint(config, amendment_id='legacy-fixture')
    fork = atlas.fork_run(dev_out_dir=str(tmp_path), run_id=source.name, new_run_id='fork')
    result = atlas.resume(dev_out_dir=str(tmp_path), run_id=fork.name)
    assert result['datasets'][0]['dataset_id'] == 'GSE1'


@pytest.mark.parametrize('trace', [False, True])
def test_failed_required_review_is_partial_with_or_without_tracing(tmp_path, trace):
    atlas, _, _, reviewer, _ = components()
    def fail(**kwargs): raise ValueError('invalid review')
    reviewer.review_relevancy = fail
    result = atlas.create_atlas(query=['fibrosis'], theme='fibrosis', generate_queries=False,
                              dev_trace=trace, dev_out_dir=str(tmp_path))
    assert result['run']['status'] == 'partial'


def test_contract_upgrade_requeues_available_truncated_text_and_invalidates_review(tmp_path):
    from ThematicAtlases.runtime.trace import DevTraceWriter
    from ThematicAtlases.runtime.lifecycle import AtlasRunLifecycle
    from ThematicAtlases.runtime.evidence import referenced_text, text_hash
    trace = DevTraceWriter(str(tmp_path), 'run', {})
    trace.checkpoint_store.put('publication_text', 'MED:1', 0, 'available', payload={
        'contract_version': 3, 'publication': {'text': 'old truncated', 'full_text_status': 'available'},
        'extraction_complete': True})
    reference = {'contract_version': 3, 'key': 'MED:1', 'sha256': text_hash('old truncated')}
    AtlasRunLifecycle.reconcile_checkpoint_contracts(trace.checkpoint_store)
    assert trace.checkpoint_store.get('publication_text', 'MED:1')['status'] == 'retryable_error'
    assert referenced_text(trace.checkpoint_store, reference) is None


def test_resume_publishes_targets_from_the_completed_harmonization(tmp_path, monkeypatch):
    atlas, _, _, _, provider = components()
    original = provider.harmonize_miniml_json

    def harmonize(**kwargs):
        result = original(**kwargs)
        result["harmonization_targets"] = [
            {"id": "source-occurrence", "pre_hz_field": "accession", "pre_hz_label": "GSE1",
             "occurrences": [{"pre_hz_label_path": "/series/iid"}]}]
        return result

    monkeypatch.setattr(provider, "harmonize_miniml_json", harmonize)
    first = atlas.create_atlas(query=["fibrosis"], theme="fibrosis", generate_queries=False,
                               dev_trace=True, dev_out_dir=str(tmp_path))
    directory, = (p for p in tmp_path.iterdir() if (p / "00_run_manifest.json").is_file())
    assert len(first["datasets"][0]["harmonization"]["targets"]) == 1
    resumed = atlas.resume(dev_out_dir=str(tmp_path), run_id=directory.name)
    assert resumed["datasets"] == first["datasets"]
    assert provider.calls == 1
