from ThematicAtlases.summary import build_atlas_summary, summary_path

from support.summary_status import SUCCESS_STATUS


NOT_RUN_STATUS = {
    "contract_version": "2.0",
    "execution": "not_run",
    "completeness": "empty",
    "evidence_confidence": "not_assessed",
    "validation": "not_run",
    "publication": "not_requested",
    "terminal_reason": "metadata_unavailable",
    "errors": [],
}


def test_summary_path_is_written_beside_atlas() -> None:
    assert str(summary_path("results/atlas.json")) == "results/atlas.summary.json"
    assert str(summary_path("results/atlas")) == "results/atlas.summary.json"


def test_build_atlas_summary_reports_operations_and_scientific_profile() -> None:
    atlas = {
        "accessions": [
            {
                "datalink_id": "GSE1",
                "metadata_repository": "geo",
                "ontology_harmonization_run_status": "completed",
                "ontology_harmonization_status": SUCCESS_STATUS,
                "publications": [{"pmid": "1", "publication_text_ref": "1"}],
                "accession_metadata": {
                    "platform": [{"iid": "GPL1", "technology": "high-throughput sequencing"}],
                    "sample": [
                        {
                            "iid": "GSM1",
                            "platform_ref": {"ref": "GPL1"},
                            "channel": [
                                {
                                    "source": {
                                        "value": "biopsy",
                                        "hz_organism_part": "lung biopsy",
                                        "hz_organism_part_id": "UBERON:0002048",
                                        "hz_organism_part_onto": "UBERON",
                                    },
                                    "organism": [{
                                        "name": "human",
                                        "hz_organism": "Homo sapiens",
                                        "hz_organism_id": "NCBITaxon:9606",
                                        "hz_organism_onto": "NCBITaxon",
                                    }],
                                    "characteristics": [
                                        {
                                            "name": "disease",
                                            "value": "fibrosis",
                                        },
                                        {"name": "hz_disease", "value": "pulmonary fibrosis"},
                                        {"name": "hz_disease_id", "value": "MONDO:0002771"},
                                        {"name": "hz_disease_onto", "value": "MONDO"},
                                        {"name": "tissue", "value": "lung"},
                                    ],
                                },
                                {
                                    "source": {"value": "lung biopsy"},
                                    "characteristics": [{"name": "tissue", "value": "lung"}],
                                },
                            ],
                        }
                    ],
                },
            },
            {
                "datalink_id": "E-MTAB-1",
                "metadata_repository": "arrayexpress",
                "ontology_harmonization_run_status": "not_run",
                "ontology_harmonization_status": NOT_RUN_STATUS,
                "accession_metadata": None,
                "publications": [{"pmid": "1", "publication_text_ref": "1"}],
            },
        ],
        "publication_texts": {
            "1": {"agentic_curator": {"judgement": "relevant"}},
            "2": {"text": "unreviewed"},
        },
    }

    summary = build_atlas_summary(atlas, atlas_path="atlas.json")

    assert summary["counts"] == {"accessions": 2, "publications": 1, "publication_texts": 2}
    assert summary["repositories"] == {"arrayexpress": 1, "geo": 1}
    assert summary["review_judgements"] == {"relevant": 1, "unreviewed": 1}
    assert summary["harmonization_run_statuses"] == {"completed": 1, "not_run": 1}
    assert summary["harmonization_execution_statuses"] == {
        "not_run": 1,
        "succeeded": 1,
    }
    assert summary["harmonization_completeness_statuses"] == {
        "complete": 1,
        "empty": 1,
    }
    assert summary["harmonization_publication_dispositions"] == {
        "not_requested": 1,
        "publishable": 1,
    }
    assert summary["harmonization_evidence_confidence_statuses"] == {
        "high": 1,
        "not_assessed": 1,
    }
    assert summary["harmonization_validation_statuses"] == {
        "not_run": 1,
        "valid": 1,
    }
    assert "harmonization_quality_statuses" not in summary
    profile = summary["scientific_profile"]
    assert profile["samples_total"] == 1
    assert profile["organisms"] == {"human": 1}
    assert profile["sample_sources"] == {"biopsy": 1, "lung biopsy": 1}
    assert profile["tissues_organs"] == {"lung": 1}
    assert profile["diseases_conditions"] == {"fibrosis": 1}
    assert profile["platform_technologies"] == {"high-throughput sequencing": 1}
    assert profile["observed_characteristics"]["disease"] == {"fibrosis": 1}
    assert profile["harmonized_characteristics"]["disease"] == {"pulmonary fibrosis": 1}


def test_native_summary_separates_retention_review_and_match_coverage():
    from ThematicAtlases.publication.documents import AtlasDocumentService
    from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
    from ThematicAtlases.domain import RunStatus
    records = [{'datalink_id': f'GSE{i}', 'metadata_repository': 'geo', 'publications': [{'pmid': str(i), 'publication_text_ref': str(i)}]} for i in range(1, 5)]
    reviews = {'1': {'agentic_curator': {'review_status': 'completed', 'judgement': 'relevant', 'confidence': 'high',
                 'criteria': [{'id': 'cohort', 'description': 'Pulmonary fibrosis cohort'}],
                 'evidence_contract_version': 4,
                 'accession_assessments': [{'accession': 'GSE1', 'decision': 'qualifies', 'confidence': 'high',
                     'criteria': [{'criterion_id': 'cohort', 'status': 'meets', 'evidence':
                        {'source_id': 'GSE1', 'source_kind': 'metadata', 'quote': 'fibrosis'}}], 'exclusion_basis': 'none', 'reason': 'Reviewed relevant dataset.'}]}},
               '2': {'agentic_curator': {'review_status': 'completed', 'judgement': 'unsure'}},
               '3': {'agentic_curator': {'review_status': 'failed'}}, '4': {}}
    document = AtlasDocumentAdapter().assemble({'accessions': records, 'publication_texts': reviews}, atlas_metadata={}, run_id='test', created_at='today', theme='fibrosis', config={}, run_status=RunStatus.PARTIAL)
    summary = AtlasDocumentService.summary(document, None)
    assert summary['dataset_review_counts'] == {'retained_candidates': 4, 'validated_relevant': 1, 'uncertain': 1, 'failed_review': 1, 'unreviewed': 1, 'not_relevant': 0}
    assert summary['harmonization_coverage']['accuracy'] is None
    assert summary['scientific_profile']['biological_donors'] is None


def test_publication_relevance_does_not_establish_dataset_acceptance():
    from ThematicAtlases.publication.summary import native_quality_summary
    from ThematicAtlases.domain import PublicationReview, Judgement
    from types import SimpleNamespace
    from support.workflow_status import SUCCESS_STATUS
    from ThematicAtlases.runtime_contracts import OperationStatusV2
    for assessments in [(), ({'accession': 'GSE1', 'decision': 'uncertain', 'confidence': 'high'},),
                        ({'accession': 'GSE2', 'decision': 'qualifies', 'confidence': 'high'},)]:
        review = PublicationReview(judgement=Judgement.RELEVANT, confidence='high',
            status=OperationStatusV2.from_dict(SUCCESS_STATUS), accession_assessments=assessments)
        document = SimpleNamespace(publications=[SimpleNamespace(publication_id='P1', review=review)],
            datasets=[SimpleNamespace(dataset_id='GSE1', publication_ids=['P1'], harmonization=None, diagnostics=[], metadata=None)])
        counts = native_quality_summary(document)['dataset_review_counts']
        assert counts['validated_relevant'] == 0
        assert counts['uncertain'] == 1


def test_contradictory_historical_qualifies_is_preserved_but_uncertain():
    from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
    from ThematicAtlases.publication.documents import AtlasDocumentService
    from ThematicAtlases.domain import AtlasDocument, RunStatus

    for source, status, quote in [("GSE2", "meets", "human"), ("GSE1", "fails", "mouse"),
                                  ("GSE1", "uncertain", None)]:
        assessment = {"accession": "GSE1", "decision": "qualifies", "confidence": "high",
            "exclusion_basis": "none", "reason": "model",
            "criteria": [{"criterion_id": "human", "status": status, "evidence":
                {"source_kind": "metadata", "source_id": source, "quote": quote} if quote else None}]}
        review = {"review_status": "completed", "strategy": "direct", "judgement": "relevant",
                  "confidence": "high", "reasoning": "model",
                  "criteria": [{"id": "human", "description": "Only human samples qualify."}],
                  "accession_assessments": [assessment]}
        record = {"datalink_id": "GSE1", "metadata_repository": "geo",
                  "publications": [{"pmid": "1", "publication_text_ref": "1"}]}
        doc = AtlasDocumentAdapter().assemble(
            {"accessions": [record], "publication_texts": {"1": {"agentic_curator": review}}},
            atlas_metadata={"atlas_id": "native", "title": "Native"}, run_id="test", created_at="today",
            theme="human", config={}, run_status=RunStatus.PARTIAL)
        read = AtlasDocument.from_mapping(doc.to_mapping())
        assert read.publications[0].review.accession_assessments[0]["decision"] == "qualifies"
        assert AtlasDocumentService.summary(read, None)["dataset_review_counts"]["uncertain"] == 1
