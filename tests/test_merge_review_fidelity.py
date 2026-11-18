"""Regressions for the merge review: historical evidence and sample identity."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from ThematicAtlases.domain import AtlasDocument
from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
from ThematicAtlases.publication.summary import _scientific_profile, sample_identity
from benchmark_ThematicAtlases.benchmark_myositis.pilot import sample_inventory
from meta_standards_converter.atlas_v1 import AtlasV1Reader


@pytest.mark.parametrize('version', ['1.0', '1.1', '1.2'])
@pytest.mark.parametrize('reasoning', [None, '', 'Explicit 1.2 reasoning.\n'])
def test_review_text_survives_repeated_native_legacy_round_trips(version, reasoning):
    payload = json.loads((Path(__file__).parent / 'fixtures/contracts/atlas-document-v1_1.json').read_text())
    payload['schema_version'] = version
    criteria = [
        {'criterion': 'thematic_relevance', 'passed': True, 'confidence': 'high',
         'evidence': '  Historical reasoning.\nExact stored text.  '},
        {'criterion': 'source_evidence', 'passed': None, 'confidence': None,
         'evidence': 'A separately stored source observation.'},
    ]
    review = {'judgement': 'relevant', 'confidence': 'high', 'criteria': criteria,
              'evidence': [{'quote': 'muscle biopsy'}]}
    if version == '1.2':
        review['reasoning'] = reasoning
    payload['publications'][0]['review'] = review
    document = AtlasDocument.from_mapping(payload)
    source = deepcopy(document.datasets[0].metadata)
    expected = reasoning if version == '1.2' and reasoning is not None else criteria[0]['evidence']
    adapter = AtlasDocumentAdapter()
    for _ in range(3):
        legacy = adapter.to_legacy(document)
        assert legacy['publication_texts']['PMID:100']['agentic_curator']['reasoning'] == expected
        document = adapter.assemble(legacy, atlas_metadata={'atlas_id': 'fixture'},
            run_id=document.run.run_id, created_at=document.run.created_at,
            theme=document.atlas.theme, config={}, run_status=document.run.status)
        mapping = document.to_mapping()
        native_review = mapping['publications'][0]['review']
        assert native_review['reasoning'] == expected
        assert native_review['criteria'] == criteria
        assert native_review['evidence'] == review['evidence']
        assert native_review['status'] is None
        assert document.datasets[0].metadata == source
        AtlasV1Reader().from_mapping(mapping)
        document = AtlasDocument.from_mapping(mapping)


def test_absent_historical_reasoning_is_not_inferred_from_other_evidence():
    from ThematicAtlases.domain import Publication, PublicationReview, Judgement, ReviewCriterion
    review = PublicationReview(Judgement.RELEVANT, criteria=(
        ReviewCriterion('other', passed=None, evidence='Do not reinterpret this as reasoning.'),))
    publication = Publication('PMID:1', review=review)
    legacy = AtlasDocumentAdapter._legacy_publication_text(publication)
    assert legacy['agentic_curator']['reasoning'] is None
    restored = AtlasDocumentAdapter()._publication_review(legacy['agentic_curator'])
    assert restored.reasoning is None
    assert restored.criteria == review.criteria


def record(accession, *ids, package_study=None):
    package = {'sample': [{'iid': identifier} for identifier in ids]}
    if package_study is not None:
        package['series'] = {'iid': package_study}
    return {'datalink_id': accession, 'accession_repository': 'arrayexpress',
            'metadata_repository': 'arrayexpress', 'accession_metadata': package}


def test_local_names_are_scoped_by_study_in_summary_and_benchmark():
    records = [record('E-MTAB-1', 'patient_1', 'patient_1'), record('E-MTAB-2', 'patient_1')]
    before = deepcopy(records)
    scientific, inventory = _scientific_profile(records), sample_inventory(records)
    assert scientific['samples_total'] == inventory['sample_rows'] == 3
    assert scientific['distinct_sample_identifiers'] == inventory['distinct_sample_identifiers'] == 2
    assert scientific['sample_identifier_overlap'] == {'arrayexpress:E-MTAB-1:patient_1': 2}
    assert inventory['identifiers_shared_between_accessions'] == 0

    assert records == before


def test_package_study_identity_takes_precedence_over_container():
    records = [record('E-MTAB-99')]
    records[0]['accession_metadata'] = {'packages': [
        record(None, 'patient_1', package_study=study)['accession_metadata']
        for study in ('E-MTAB-1', 'E-MTAB-2')]}
    scientific, inventory = _scientific_profile(records), sample_inventory(records)
    assert scientific['samples_total'] == inventory['sample_rows'] == 2
    assert scientific['distinct_sample_identifiers'] == inventory['distinct_sample_identifiers'] == 2
    assert inventory['by_accession']['E-MTAB-99']['identifiers'] == [
        'arrayexpress:E-MTAB-1:patient_1', 'arrayexpress:E-MTAB-2:patient_1']


@pytest.mark.parametrize('identifier, expected', [
    ('GSM123', 'geo:GSM123'), ('gsm123', 'geo:GSM123'),
    ('SAMN123', 'biosample:SAMN123'), ('SAMEA123', 'biosample:SAMEA123'),
    ('SAMD123', 'biosample:SAMD123'), ('ERS123', 'insdc-sample:ERS123'),
    ('SRS123', 'insdc-sample:SRS123'), ('DRS123', 'insdc-sample:DRS123'),
])
def test_global_accessions_share_identity_without_changing_source(identifier, expected):
    records = [record('E-MTAB-1', identifier), record('E-MTAB-2', identifier)]
    before = deepcopy(records)
    assert sample_identity({'iid': identifier}, {}) == expected
    assert sample_inventory(records)['sample_identifier_overlap'] == {expected: 2}
    assert _scientific_profile(records)['distinct_sample_identifiers'] == 1
    assert records == before


@pytest.mark.parametrize('identifier', ['GSMcontrol', 'GSM123_extra', 'SAMNcontrol', 'ERScontrol', 'patient:1'])
def test_accession_prefixes_and_separators_do_not_create_false_identity(identifier):
    a = sample_identity({'iid': identifier}, record('E-MTAB-1'))
    b = sample_identity({'iid': identifier}, record('E-MTAB-2'))
    assert a != b
    assert a.startswith('arrayexpress:E-MTAB-1:')
    assert a.count(':') == 2


def test_missing_study_leaves_local_identity_unresolved_and_rows_present():
    records = [record(None, 'patient_1', None)]
    assert sample_identity({'iid': 'patient_1'}, records[0]) is None
    scientific, inventory = _scientific_profile(records), sample_inventory(records)
    assert scientific['samples_total'] == inventory['sample_rows'] == 2
    assert scientific['distinct_sample_identifiers'] == inventory['distinct_sample_identifiers'] == 0
    assert scientific['sample_rows_without_identifiers'] == inventory['rows_without_sample_identifier'] == 1
    assert scientific['sample_rows_with_unresolved_identity'] == inventory['rows_with_unresolved_sample_identity'] == 1


def test_package_accession_supplies_scope_and_uses_identity_not_fallback_provider():
    sample = {'iid': 'patient_1'}
    source = {'metadata_repository': 'ena'}
    package = {'series': {'accession': [{'value': 'E-MTAB-1'}]}}
    assert sample_identity(sample, source, package=package) == 'arrayexpress:E-MTAB-1:patient_1'


def test_repeated_records_preserve_rows_without_inventing_cross_study_overlap():
    records = [record(None, 'patient_1'), record(None, 'patient_1'),
               record('E-MTAB-1', 'patient_1'), record('E-MTAB-1', 'patient_1')]
    scientific, inventory = _scientific_profile(records), sample_inventory(records)
    assert scientific['samples_total'] == inventory['sample_rows'] == 4
    assert scientific['distinct_sample_identifiers'] == inventory['distinct_sample_identifiers'] == 1
    assert scientific['sample_rows_with_unresolved_identity'] == inventory['rows_with_unresolved_sample_identity'] == 2
    assert inventory['identifiers_shared_between_accessions'] == 0
    # An unattributed source must not make a mixed inventory unserializable.
    assert json.loads(json.dumps(inventory, sort_keys=True))['sample_rows'] == 4
