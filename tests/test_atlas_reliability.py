"""Evidence fidelity regressions from the frozen myositis pilot."""
from copy import deepcopy

import pytest

from ThematicAtlases.collector.collector import AtlasCollector
from ThematicAtlases.domain import AtlasDocument, DatasetStatus, RunStatus
from ThematicAtlases.filterer.review import PublicationTextReviewer
from ThematicAtlases.harmonizer.harmonizer import AtlasHarmonizer
from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
from ThematicAtlases.publication.summary import _scientific_profile
from meta_standards_converter.atlas_v1 import AtlasV1Reader
from support.miniml_boundary import package_mapping
from support.summary_status import SUCCESS_STATUS


def assemble(record, *, review=None, targets=None, status=None):
    record = deepcopy(record)
    record.setdefault('datalink_id', 'GSE1')
    record.setdefault('metadata_repository', 'geo')
    record.setdefault('publications', [{'pmid': '1', 'publication_text_ref': 'p'}])
    if status:
        record['ontology_harmonization_status'] = status
    return AtlasDocumentAdapter().assemble(
        {'accessions': [record], 'publication_texts': {'p': {'agentic_curator': review}}},
        atlas_metadata={}, run_id='test', created_at='2026-11-18T00:00:00Z',
        theme='IBM', config={}, run_status=RunStatus.PARTIAL,
        harmonization_details=[{'datalink_id': 'GSE1', 'harmonization_targets': targets or []}],
    )


def test_native_projects_each_verified_occurrence_and_match():
    metadata = package_mapping()
    metadata['sample'] = [{'iid': f'GSM{i}', 'title': 'muscle'} for i in (1, 2)]
    target = {'id': 't1', 'pre_hz_label': 'muscle', 'source': 'metadata',
              'occurrences': [{'pre_hz_label_path': f'/sample/{i}/title'} for i in (0, 1)],
              'match': {'label': 'skeletal muscle', 'accession': 'UBERON:0001134', 'framework': 'uberon'}}
    document = assemble({'accession_metadata': metadata}, targets=[target], status=SUCCESS_STATUS)
    result = document.datasets[0].harmonization.targets
    assert [(t.raw_value, t.path, t.match.accession) for t in result] == [
        ('muscle', f'/sample/{i}/title', 'UBERON:0001134') for i in (0, 1)]
    assert result[0].provenance['target_id'] == 't1'
    assert document.datasets[0].metadata == metadata
    AtlasV1Reader().from_mapping(document.to_mapping())


@pytest.mark.parametrize('target', [
    {'path': '/missing'}, {'path': '/sample/0/title', 'raw_value': 'invented'},
])
def test_unresolvable_projection_never_fabricates_raw_values(target):
    document = assemble({'accession_metadata': {'sample': [{'title': 'muscle'}]}},
                        targets=[target], status=SUCCESS_STATUS)
    dataset = document.datasets[0]
    assert not dataset.harmonization.targets
    assert dataset.harmonization.status.completeness.value == 'partial'
    assert any(d.code == 'harmonization_projection_unresolved' for d in dataset.diagnostics)


@pytest.mark.parametrize('enabled', [True, False])
def test_missing_required_review_without_publication_links_is_partial(enabled):
    document = AtlasDocumentAdapter().assemble({'accessions': [{'datalink_id': 'GSE1',
        'metadata_repository': 'geo', 'accession_metadata': package_mapping()}]},
        atlas_metadata={}, run_id='test', created_at='today', theme='fibrosis',
        config={'thematic_review': enabled}, run_status=RunStatus.COMPLETE)
    assert document.run.status is (RunStatus.PARTIAL if enabled else RunStatus.COMPLETE)


def test_missing_raw_value_can_be_resolved_from_verified_pointer():
    document = assemble({'accession_metadata': {'sample': [{'title': 'muscle'}]}},
                        targets=[{'path': '/sample/0/title'}], status=SUCCESS_STATUS)
    assert document.datasets[0].harmonization.targets[0].raw_value == 'muscle'


def test_identity_projection_retains_original_document_fingerprint():
    import hashlib
    import json
    metadata = {'sample': [{'title': 'muscle'}]}
    document = assemble({'accession_metadata': metadata}, targets=[{'path': '/sample/0/title'}], status=SUCCESS_STATUS)
    provenance = document.datasets[0].harmonization.targets[0].provenance
    assert provenance['source_sha256'] == hashlib.sha256(json.dumps(metadata, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
    assert provenance['source_fingerprint_basis'] == 'unannotated_source_json'


def test_projection_without_metadata_cannot_prove_a_declared_raw_value():
    document = assemble({'accession_metadata': None}, targets=[{'path': '/sample/0/title', 'raw_value': 'muscle'}], status=SUCCESS_STATUS)
    assert not document.datasets[0].harmonization.targets
    assert document.datasets[0].harmonization.status.completeness.value == 'partial'


def test_native_statuses_do_not_confuse_metadata_with_harmonization_failure():
    failure = {**SUCCESS_STATUS, 'execution': 'failed', 'publication': 'blocked',
               'terminal_reason': 'model_failure'}
    document = assemble({'accession_metadata': {'accession': 'GSE1'}, 'metadata_status': 'available',
                         'accession_repository': 'geo'}, status=failure)
    assert document.datasets[0].metadata_status.execution.value == 'succeeded'
    record, = AtlasDocumentAdapter().to_legacy(document)['accessions']
    assert record['metadata_status'] == 'available'
    assert record['accession_repository'] == 'geo'
    assert record['accession_metadata'] == {'accession': 'GSE1'}


def test_alias_payload_replacement_preserves_canonical_accession_capability():
    first = {'datalink_id': 'GSE1', 'accession_repository': 'geo', 'metadata_repository': 'geo',
             'metadata_status': 'partial', 'accession_metadata': {'series': {'iid': 'GSE1'}},
             'verified_accession_aliases': ['E-MTAB-1']}
    later = {'datalink_id': 'E-MTAB-1', 'accession_repository': 'arrayexpress', 'metadata_repository': 'ena',
             'metadata_status': 'available', 'accession_metadata': {'series': {'iid': 'E-MTAB-1'}},
             'metadata_conversion': {'attempt_id': 'winner', 'outcome': {'validation': 'valid'}}}
    merged, = AtlasCollector()._deduplicate_repository_aliases([first, later])
    assert merged['datalink_id'] == 'GSE1'
    assert merged['accession_repository'] == 'geo'
    assert merged['metadata_repository'] == 'ena'
    assert merged['metadata_conversion'] == later['metadata_conversion']
    assert merged['accession_metadata'] == later['accession_metadata']
    assert AtlasHarmonizer()._eligibility_reason(merged) is None


def test_publication_link_is_not_a_completed_review():
    document = assemble({'metadata_status': 'unavailable'})
    assert document.datasets[0].status == DatasetStatus.DISCOVERED


@pytest.mark.parametrize('old_judgement', [None, 'not_relevant'])
def test_failed_review_preserves_failure_without_stale_assessment(old_judgement):
    value = {'review_status': 'failed', 'judgement': old_judgement, 'confidence': 'high',
             'error': {'error_type': 'InvalidModelOutputError', 'correlation_id': 'failure-1',
                       'contract_version': '1.0'}}
    document = assemble({}, review=value)
    review = document.publications[0].review
    assert review is not None and review.status.execution.value == 'failed'
    assert review.judgement is None and review.confidence is None
    assert not any(c.passed is not None or c.confidence for c in review.criteria)
    rebuilt = AtlasDocument.from_mapping(document.to_mapping())
    assert rebuilt == document
    assert AtlasDocumentAdapter().to_legacy(rebuilt)['publication_texts'][document.publications[0].publication_id]['agentic_curator']['review_status'] == 'failed'
    AtlasV1Reader().from_mapping(document.to_mapping())


def test_explicit_failed_operation_clears_stale_review_even_without_legacy_marker():
    status = {**SUCCESS_STATUS, 'execution':'failed', 'completeness':'empty',
              'confidence':'not_assessed', 'validation':'invalid', 'publication':'review_required',
              'terminal_reason':'review_failed'}
    document = assemble({}, review={'status':status, 'judgement':'relevant', 'confidence':'high'})
    review = document.publications[0].review
    assert review.status.execution.value == 'failed'
    assert review.judgement is None and review.confidence is None


@pytest.mark.parametrize('marker', [{'review_status':'failed'}, {'status':{'execution':'failed'}},
                                  {'status':{'execution':'not_run'}}])
def test_failed_or_unrun_review_cannot_be_normalized_into_exclusion(marker):
    reviewer = PublicationTextReviewer()
    raw = {**marker, 'judgement':'not_relevant', 'confidence':'high',
           'accessions_to_remove':[{'accession':'GSE1'}]}
    assert reviewer.normalized_review_judgement({'agentic_curator':raw}) == ''
    assert reviewer.removed_accessions({'agentic_curator':raw}) == set()
    result = reviewer.agentic_curator_review('IBM', raw)
    assert result['review_status'] != 'completed'
    assert result.get('judgement') is None and result.get('confidence') is None


def test_returned_failed_review_is_not_an_available_checkpoint(tmp_path):
    from ThematicAtlases.checkpoint import CheckpointStore
    store = CheckpointStore(tmp_path/'checkpoint.sqlite3')
    class Reviewer:
        def review_relevancy(self, **kwargs):
            return {'review_status':'failed', 'judgement':'not_relevant', 'confidence':'high'}
    outcome = PublicationTextReviewer()._review_checkpoint_item(publication_ref='p',
        publication_text={'text':'muscle biopsy'}, context={}, theme='IBM', reviewer=Reviewer(),
        checkpoint_store=store, index=0, input_hash='input', identity_hash='identity',
        strategy='direct', reviewer_identity={}, criteria=[])
    assert outcome['failed'] == 1 and outcome['reviewed'] == 0
    assert store.items('thematic_review')[0]['status'] == 'terminal_error'


def test_review_checkpoint_context_preserves_omission_counts():
    coverage = {'truncated':True, 'omitted_entries':3, 'max_chars':2000}
    context = PublicationTextReviewer._metadata_context({'accessions':['GSE1'],
        'metadata_statuses':{'GSE1':'available'}, 'metadata':[{'accession':'GSE1',
        'status':'available', 'context':'muscle', 'context_coverage':coverage}]})
    assert context['context_coverage'] == [{'accession':'GSE1', **coverage}]


def test_complete_native_review_keeps_assessments_and_reasoning_separate():
    review = {'judgement': 'relevant', 'confidence': 'high', 'reasoning': 'Interpretation.',
              'criteria': [{'id': 'tissue', 'description': 'Skeletal muscle.'}],
              'accession_assessments': [{'accession': 'GSE1', 'decision': 'qualifies',
                  'exclusion_basis': 'none', 'confidence': 'high', 'reason': 'Source matches.',
                  'criteria': [{'criterion_id': 'tissue', 'status': 'meets', 'evidence': {
                      'source_kind': 'publication_text', 'source_id': 'publication_text', 'quote': 'muscle biopsy'}}]}],
              'review_revision': 'test', 'evidence_contract_version': 2}
    document = assemble({}, review=review)
    native = document.publications[0].review
    assert list(native.accession_assessments) == review['accession_assessments']
    assert list(native.criteria_definitions) == review['criteria']
    assert native.reasoning == 'Interpretation.'
    assert not any(c.evidence == native.reasoning for c in native.criteria)
    legacy = AtlasDocumentAdapter().to_legacy(document)['publication_texts'][document.publications[0].publication_id]['agentic_curator']
    assert legacy['accession_assessments'] == review['accession_assessments']
    AtlasV1Reader().from_mapping(document.to_mapping())


@pytest.mark.parametrize('publications', [[{'publication_text_ref': 'missing'}], [{}], []])
def test_missing_text_or_publication_cannot_exclude_a_dataset(publications):
    records = [{'datalink_id': 'GSE1', 'publications': publications}]
    retained, _ = PublicationTextReviewer().filtered_result(records, {}, 'not_relevant', True)
    assert len(retained) == 1


def test_summary_preserves_observations_and_counts_package_rows_and_overlap():
    package = {'platform': [{'iid': 'GPL1', 'technology': 'RNA-seq'}], 'sample': [
        {'iid': 'GSM1', 'channel': [{'characteristics': [
            {'name': 'disease', 'value': 'fibrosis'},
            {'name': 'hz_disease', 'value': 'pulmonary fibrosis'},
            {'name': 'hz_disease_id', 'value': 'MONDO:1'},
            {'name': 'hz_disease_onto', 'value': 'mondo'}]}]}]}
    records = [{'datalink_id': 'GSE1', 'metadata_repository': 'geo', 'accession_metadata': [package]},
               {'datalink_id': 'GSE2', 'metadata_repository': 'geo', 'accession_metadata': package}]
    profile = _scientific_profile(records)
    assert profile['samples_total'] == 2
    assert profile['distinct_sample_identifiers'] == 1
    assert profile['sample_identifier_overlap'] == {'geo:GSM1': 2}
    assert profile['observed_characteristics']['disease'] == {'fibrosis': 2}
    assert profile['harmonized_characteristics']['disease'] == {'pulmonary fibrosis': 2}
    assert profile['platform_technologies'] == {}
    assert profile['biological_donors'] is None


@pytest.mark.parametrize('ref', [None, {'ref': 'GPL-other'}])
def test_invalid_or_absent_platform_reference_stays_unknown(ref):
    from ThematicAtlases.publication.summary import _sample_platforms
    assert _sample_platforms({'platform_ref': ref}, {'GPL1': {'RNA-seq'}}) == set()


@pytest.mark.parametrize('identifier', [None, '', '  '])
def test_blank_platform_identity_cannot_create_a_sample_association(identifier):
    source = {'platform': [{'iid': identifier, 'technology': 'RNA-seq'}],
              'sample': [{'iid': 'GSM1', 'platform_ref': {'ref': identifier}}]}
    before = deepcopy(source)
    profile = _scientific_profile([{'datalink_id': 'GSE1',
        'metadata_repository': 'geo', 'accession_metadata': source}])
    assert profile['platform_technologies'] == {}
    assert profile['unknown_samples']['platform_technologies'] == 1
    assert source == before


def test_alias_components_preserve_complete_payload_and_close_bridges():
    partial = {'datalink_id': 'GSE1', 'metadata_status': 'partial',
               'accession_metadata': {'series': {'accession': ['GSE1']}, 'sample': []}}
    full = {'datalink_id': 'E-GEOD-1', 'metadata_status': 'available',
            'accession_metadata': {'series': {'accession': ['E-GEOD-1']}, 'sample': [{'iid': 'GSM1'}]}}
    bridge = {'datalink_id': 'GSE1', 'metadata_status': 'partial',
              'accession_metadata': {'series': {'accession': ['GSE1', 'E-GEOD-1']}, 'sample': []}}
    owner = AtlasCollector()
    for records in ([partial, full, bridge], [full, partial, bridge]):
        merged, = owner._deduplicate_repository_aliases(records)
        assert merged['accession_metadata'] == full['accession_metadata']
        assert merged['metadata_status'] == 'available'
        assert merged['metadata_alternatives']


def test_verified_provider_fallback_does_not_change_accession_capability():
    owner = AtlasHarmonizer()
    assert owner._eligibility_reason({'datalink_id': 'E-MTAB-1',
        'accession_repository': 'arrayexpress', 'metadata_repository': 'ena'}) is None


@pytest.mark.parametrize('version', ['1.0', '1.1'])
def test_legacy_document_unknown_axes_are_not_inferred(version):
    from support.atlas_document_v1 import _document
    payload = _document().to_mapping()
    payload['schema_version'] = version
    for dataset in payload['datasets']:
        dataset.pop('metadata_status', None)
        dataset.pop('accession_repository', None)
    document = AtlasDocument.from_mapping(payload)
    assert document.datasets[0].metadata_status is None
    assert document.datasets[0].accession_repository is None
    assert document.to_mapping()['schema_version'] == '1.2'


def test_partial_metadata_status_retains_safe_latest_failure():
    error = {'error_type': 'TimeoutError', 'provider': 'ena', 'correlation_id': 'failure', 'contract_version':'1.0'}
    document = assemble({'metadata_status':'partial', 'accession_metadata':{'sample':[]},
        'metadata_conversion': {'outcome': {'validation':'valid','completeness':'partial'},
                                'last_failure': {'execution':'failed','error':error}}})
    status = document.datasets[0].metadata_status
    assert status.execution.value == 'degraded'
    assert status.errors[0].error_type == 'TimeoutError'


def test_projection_maps_source_pointers_after_annotation_insertion():
    from meta_standards_converter.miniml import (MINiMLHarmonizationPatch,
        apply_miniml_harmonization_patch_with_provenance, miniml_source_fingerprint)
    from meta_standards_converter.runtime_contracts import OperationStatusV2
    source = package_mapping()
    source['sample'] = [{'iid': 'GSM1', 'channel': [{'characteristics': [
        {'name': 'sex', 'value': 'Male'}, {'name': 'cohort', 'value': 'Human ADPKD kidney'}]}]}]
    patch = MINiMLHarmonizationPatch(base_sha256=miniml_source_fingerprint(source), adds=({
        'path': '/sample/0/channel/0/characteristics/0',
        'harmonized_value': {'field': 'sex', 'value': 'male', 'term_source_ref': 'NCIT',
                             'term_accession_number': 'NCIT:C20197', 'hierarchy_depth': 0}},))
    application = apply_miniml_harmonization_patch_with_provenance(source, patch)
    pointer = '/sample/0/channel/0/characteristics/1/value'
    details = {'source_provenance': application.provenance(), 'harmonization_targets': [
        {'id': label, 'pre_hz_label': label, 'derivation': 'split',
         'occurrences': [{'pre_hz_label_path': pointer}]} for label in ('ADPKD', 'kidney')]}
    diagnostics = []
    result = AtlasDocumentAdapter()._harmonization(details, OperationStatusV2.from_dict(SUCCESS_STATUS), application.document, diagnostics)
    assert not diagnostics
    assert len(result.targets) == 2
    for target in result.targets:
        assert target.raw_value == 'Human ADPKD kidney'
        assert target.path == application.source_pointer_map[pointer]
        assert target.provenance['original_pointer'] == pointer
        assert target.provenance['source_sha256'] == application.source_sha256
    # A legacy annotation-bearing export without frozen input cannot prove association.
    details.pop('source_provenance')
    result = AtlasDocumentAdapter()._harmonization(details, OperationStatusV2.from_dict(SUCCESS_STATUS), application.document, diagnostics)
    assert not result.targets
    assert result.status.completeness.value == 'partial'


@pytest.mark.parametrize('aliases', [{'id': 'group'}, {'target_id': 'group'}, {'id': 'group', 'target_id': 'group'}, {}])
def test_target_identity_aliases_group_occurrences_and_keep_legacy_unknown(aliases):
    from ThematicAtlases.publication.summary import native_quality_summary
    metadata = package_mapping()
    metadata['sample'] = [{'iid': f'GSM{i}', 'title': 'muscle'} for i in (1, 2)]
    target = {**aliases, 'occurrences': [{'path': f'/sample/{i}/title'} for i in (0, 1)]}
    document = assemble({'accession_metadata': metadata}, targets=[target], status=SUCCESS_STATUS)
    projected = document.datasets[0].harmonization.targets
    assert len(projected) == 2
    assert all(t.provenance.get('target_id') == ('group' if aliases else None) for t in projected)
    quality = native_quality_summary(document)['harmonization_coverage']
    assert quality['target_groups'] == (1 if aliases else 0)
    assert quality['occurrences_without_target_id'] == (0 if aliases else 2)
    AtlasV1Reader().from_mapping(document.to_mapping())


def test_conflicting_target_aliases_are_explicitly_unresolved():
    metadata = package_mapping(); metadata['sample'] = [{'iid': 'GSM1', 'title': 'muscle'}]
    document = assemble({'accession_metadata': metadata}, targets=[{
        'id': 'one', 'target_id': 'two', 'path': '/sample/0/title'}], status=SUCCESS_STATUS)
    assert not document.datasets[0].harmonization.targets
    assert any('conflicting target identifier aliases' in d.message for d in document.datasets[0].diagnostics)
