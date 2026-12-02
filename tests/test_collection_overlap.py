from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.workflows.worker import TraceStageWorker


def test_managed_review_can_run_during_metadata_and_yields_at_final_review(tmp_path):
    store = CheckpointStore(tmp_path / 'atlas_run.sqlite3')
    worker = TraceStageWorker()
    worker._stage = 'review'
    store.set_meta('pipeline_position', dict(phase='downstream', stage='metadata', state='running', early_review=True))
    assert worker._worker_allowed(store)
    worker._stage = 'metadata'
    assert not worker._worker_allowed(store)
    worker._stage = 'review'
    store.set_meta('pipeline_position', dict(stage='review', state='running'))
    assert not worker._worker_allowed(store)


def test_checkpoint_frontier_is_ordered_bounded_and_preserves_missing(tmp_path):
    store = CheckpointStore(tmp_path / 'atlas_run.sqlite3')
    for key in ('a', 'b'):
        store.put('publication_text', key, 1, 'available', payload={
            'extraction_complete': True, 'next_retry_at': 42, 'publication': {'text': 'body'}})
    rows = store.item_states('publication_text', ['b', 'missing', 'a', 'b'])
    assert list(rows) == ['b', 'a']
    assert rows['b']['status'] == 'available'
    assert rows['b']['extraction_complete'] and rows['b']['retry_at'] == 42
    assert 'publication' not in rows['b']
    assert store.item_states('publication_text', [str(n) for n in range(1100)]) == {}


def test_legacy_cache_precedes_receipt_decode_and_detects_replacement(tmp_path, monkeypatch):
    from ThematicAtlases.runtime import conversion_records
    from checkpoint_fixtures import conversion_payload
    path = tmp_path / 'atlas_run.sqlite3'
    store = CheckpointStore(path)
    def save(attempt):
        payload = conversion_payload()
        payload['attempt_id'] = attempt
        # Recreate the inline on-disk format used before block-backed checkpoints.
        with store._connection() as db:
            store._put_row(db, 'metadata_conversion', 'geo:GSE1', 0, 'available', store._json(payload), None, None, None)
    save('first')
    first = store.get('metadata_conversion','geo:GSE1',summary=True)
    reference = conversion_records.projected_payload(store, first)
    second = CheckpointStore(path)
    def no_decode(*args, **kwargs):
        raise AssertionError('warm legacy read decoded its full receipt')
    with monkeypatch.context() as guard:
        guard.setattr(second, '_item', no_decode)
        guard.setattr(conversion_records, 'inline_payload', no_decode)
        again = second.get('metadata_conversion','geo:GSE1',summary=True)
        assert again == first
        assert second.items('metadata_conversion', summary=True) == [first]
        assert conversion_records.projected_payload(second,again) == reference
    save('replacement')
    assert second.get('metadata_conversion','geo:GSE1',summary=True)['legacy_version'] == 'replacement'


def test_interrupt_between_study_and_review_then_reuse_final_and_recheck_changed_text(tmp_path):
    import time
    from threading import Event
    from ThematicAtlases.bootstrap import AtlasRuntimeFactory
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.workflows.collection_overlap import CollectionOverlap, PublicationFrontier
    from support.metadata_conversion import Converter, outcome
    from test_review_snapshot import Reviewer
    store = CheckpointStore(tmp_path/'trace'/'atlas_run.sqlite3')
    repo = ['geo']
    factory = AtlasRuntimeFactory(metadata_repositories=repo)
    model = Reviewer()
    options = dict(theme='fibrosis', reviewer=model, strategy='direct', max_review_criteria=12,review_filter='none')
    publication = dict(source='MED',epmc_id='1',pmid='1',title='Fibrosis')
    records = [dict(datalink_id='GSE1',publications=[publication])]
    def put_text(text):
        store.put('publication_text','MED:1',0,'available',payload=dict(extraction_complete=True,publication={
            **publication,'text':text,'text_source':'abstractText','full_text_status':'unavailable'}))
    put_text('first text')
    store.put('datalinks','MED:1',0,'available',payload={'rows':records})
    store.put('pubmed_gds_links','1',0,'available',payload={'target_uids':['12']})
    MetadataConversionAdapter('geo',converter=Converter(outcome('GSE1'))).collect(records,store)
    interrupted = CollectionOverlap(store,factory,repo,options)
    interrupted.close()
    assert store.get('thematic_review','direct:1') is None
    collector = factory.build_collector()
    frontier = PublicationFrontier(records,collector,repo,store)
    assert not frontier.ready(frontier.studies)
    store.put('gds_summaries','12',0,'available',payload={})
    early = CollectionOverlap(store,factory,repo,options)
    try:
        early.start_review(records)
        for _ in range(200):
            if store.get('thematic_review','direct:1'):
                break
            if early.task.done():
                early.task.result()
            time.sleep(.01)
        assert store.get('thematic_review','direct:1')['status'] == 'available'
    finally:
        early.close()
    assert len(model.calls) == 1
    rows = collector.available_accession_metadata(records,repo,store)
    filterer = factory.build_filterer()
    def final():
        texts = filterer.collect_publication_texts(rows,checkpoint_store=store)
        attached = filterer.accessions_with_publication_text_refs(rows,texts)
        return filterer.review_and_filter_publications(attached,texts,'fibrosis','none',reviewer=model,checkpoint_store=store)
    previous = store.get('thematic_review','direct:1')['payload']['input_hash']
    final()
    assert len(model.calls) == 1
    put_text('different text')
    final()
    assert len(model.calls) == 2
    assert store.get('thematic_review','direct:1')['payload']['input_hash'] != previous


def test_known_study_runs_during_outstanding_text_without_duplicate_provider_calls(tmp_path, monkeypatch):
    from threading import Event
    from ThematicAtlases.bootstrap import AtlasRuntimeFactory
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.workflows.collection_overlap import CollectionOverlap
    from ThematicAtlases.runtime.views import CheckpointViews
    from support.metadata_conversion import Converter, outcome
    store = CheckpointStore(tmp_path/'db.sqlite')
    factory = AtlasRuntimeFactory(metadata_repositories=['geo'])
    collector = factory.build_collector()
    pub = dict(source='MED',epmc_id='7')
    roots = [dict(datalink_id=x, publications=[pub]) for x in ('GSM1','GSE3','GSE2')]
    store.put('geo_resolution','GSM1',0,'available',payload={'gse_accession':'GSE2'})
    converter = Converter(outcome('GSE2'),outcome('GSE3'),outcome('GSE4'))
    adapter = MetadataConversionAdapter('geo',converter=converter)
    handler = collector.metadata_handler('geo')
    handler._conversion = adapter
    monkeypatch.setattr(collector, 'metadata_handler', lambda repository: handler)
    monkeypatch.setattr(factory, 'build_collector', lambda:collector)
    monkeypatch.setattr(CheckpointViews, 'discovery', lambda *a,**kw:roots)
    session = CollectionOverlap(store,factory,['geo'],None)
    try:
        session.start_known([pub])
        session.task.result(timeout=5)
        assert [a for a,kw in converter.calls] == ['GSE2','GSE3']
        session.finish_discovery()
        final = collector.collect_accession_metadata(roots+[dict(datalink_id='GSE4',publications=[pub])],['geo'],store)
        assert [r['datalink_id'] for r in final] == ['GSE2','GSE3','GSE4']
        assert len(converter.calls) == 3
    finally:
        session.close()
