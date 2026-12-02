from threading import Thread

import pytest

from ThematicAtlases.runtime.checkpoint import CheckpointStore
from ThematicAtlases.workflows.collection_overlap import current, managed_collection


def test_sequential_overrides_legacy_overlap(monkeypatch, tmp_path):
    monkeypatch.setenv('TA_RUNNER_MODE', 'sequential')
    monkeypatch.setenv('TA_COLLECTION_OVERLAP', '1')
    store = CheckpointStore(tmp_path/'db.sqlite')
    with managed_collection(store, object(), ['geo'], enabled=True, review_options=None):
        assert current(store) is None


def test_exclusive_owner_blocks_other_stage_and_unconfigured_caller(tmp_path, monkeypatch):
    from ThematicAtlases.runtime.runner import trace_runner
    monkeypatch.setenv('TA_RUNNER_MODE', 'sequential')
    errors = []
    with trace_runner(tmp_path/'trace', 'main'):
        monkeypatch.delenv('TA_RUNNER_MODE')
        def worker():
            try:
                with trace_runner(tmp_path/'trace', 'review'):
                    errors.append('allowed')
            except RuntimeError as exc:
                errors.append(str(exc))
        thread = Thread(target=worker)
        thread.start()
        thread.join(3)
    assert len(errors) == 1 and 'main' in errors[0] and 'pid' in errors[0]
    with trace_runner(tmp_path/'trace', 'metadata'):
        pass


def test_invalid_mode_rejected(monkeypatch):
    from ThematicAtlases.runtime.runner import runner_mode
    monkeypatch.setenv('TA_RUNNER_MODE', 'parallel')
    with pytest.raises(ValueError, match='TA_RUNNER_MODE'):
        runner_mode()


def test_resume_converts_known_studies_before_text_and_recovers_interruption(tmp_path, monkeypatch):
    from ThematicAtlases.atlas import Atlas
    from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
    from ThematicAtlases.runtime.views import CheckpointViews
    from support.metadata_conversion import Converter, outcome
    from test_resume_contract import _run_dir

    monkeypatch.setenv('TA_RUNNER_MODE', 'sequential')
    run = _run_dir(tmp_path, {'metadata_repositories': ['geo'], 'collect_metadata': True})
    store = CheckpointStore(run/'atlas_run.sqlite3')
    store.set_meta('pipeline_position', dict(discovery_complete=True, stage='metadata', state='running'))
    store.put('publication_text', 'MED:7', 0, 'retryable_error', payload={'next_retry_at': 1})
    pub = dict(source='MED', epmc_id='7')
    rows = [dict(datalink_id=x, publications=[pub]) for x in ('GSE3', 'GSE2')]
    monkeypatch.setattr(CheckpointViews, 'discovery', lambda *a, **kw: rows)
    converter = Converter(outcome('GSE3'), KeyboardInterrupt(), outcome('GSE2'), outcome('GSE4'))
    phases = []

    class RecordingAtlas(Atlas):
        def _collect_for_internal(self, options):
            phases.append('publication-text')
            assert [a for a, _ in converter.calls] == ['GSE3', 'GSE2', 'GSE2']
            return collector.collect_accession_metadata(rows + [dict(datalink_id='GSE4', publications=[pub])],
                                                       ['geo'], store)

        def _pause_at_stage(self, *, trace, stage, result):
            return result

    atlas = RecordingAtlas(metadata={})
    collector = atlas._runtime_factory.build_collector()
    handler = collector.metadata_handler('geo')
    handler._conversion = MetadataConversionAdapter('geo', converter=converter)
    monkeypatch.setattr(collector, 'metadata_handler', lambda repository: handler)
    monkeypatch.setattr(atlas._runtime_factory, 'build_collector', lambda: collector)
    kwargs = dict(dev_out_dir=str(run.parent), run_id=run.name, stop_after='metadata')
    with pytest.raises(KeyboardInterrupt):
        atlas.resume(**kwargs)
    assert phases == []
    assert store.get('metadata_conversion', 'geo:GSE3', summary=True)['status'] == 'available'
    result = atlas.resume(**kwargs)
    assert phases == ['publication-text']
    assert [row['datalink_id'] for row in result] == ['GSE3', 'GSE2', 'GSE4']
    assert [a for a, _ in converter.calls] == ['GSE3', 'GSE2', 'GSE2', 'GSE4']


def test_legacy_repeated_geo_parse_failure_waits_for_backoff():
    from datetime import datetime, timezone
    from ThematicAtlases.runtime.metadata_recovery import retry_at
    attempt = {'stage': 'metadata_conversion', 'key': 'geo:GSE1', 'error_type': 'ParseError',
               'status': 'retryable_error', 'attempt_count': 4, 'last_attempt_at': '2026-12-02 12:14:41',
               'retry_at': 0}
    when = datetime.fromisoformat(attempt['last_attempt_at']).replace(tzinfo=timezone.utc).timestamp()
    assert retry_at(attempt) > when
    assert retry_at({**attempt, 'error_type': 'ManualRetry'}) == 0


def test_discovery_actionability_observes_saved_fulltext_cooldown(tmp_path, monkeypatch):
    from ThematicAtlases.runtime import checkpoint
    store = CheckpointStore(tmp_path/'db.sqlite')
    store.put('publication_text', 'MED:7', 0, 'retryable_error', payload={'next_retry_at': 1200})
    monkeypatch.setattr(checkpoint.time, 'time', lambda: 1100)
    assert not store.has_actionable_boundary('discovery')
    monkeypatch.setattr(checkpoint.time, 'time', lambda: 1200)
    assert store.has_actionable_boundary('discovery')
