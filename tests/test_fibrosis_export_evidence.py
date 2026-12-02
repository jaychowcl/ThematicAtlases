from ThematicAtlases.domain.atlas import AtlasDocument, RunStatus
from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
from ThematicAtlases.publication.documents import AtlasDocumentService
import pytest

IDS = ["has_transcriptomic_assay", "samples_are_human_derived", "at_least_one_fibrotic_sample"]

@pytest.mark.parametrize("accession,quote", [
    ("GSE70867","This SuperSeries is composed of the SubSeries listed below."),
    ("GSE38958","Idiopathic pulmonary fibrosis is a chronic, progressive fibrosing interstitial disease."),
    ("GSE76809","Study: Multi-tissue functional genomic study of systemic sclerosis"),
])
def test_weak_old_metadata_cannot_be_exported_as_confirmed(accession,quote):
    assessment = {"accession":accession,"decision":"qualifies","confidence":"high","reason":"reviewed",
        "exclusion_basis":"none", "criteria":[{"criterion_id":i,"status":"meets","evidence":{
        "source_kind":"metadata","source_id":accession,"quote":quote}} for i in IDS]}
    review = {"judgement":"relevant","confidence":"high","reasoning":"reviewed","review_status":"completed",
              "evidence_contract_version":4,"criteria":[{"id":i,"description":i} for i in IDS],
              "accession_assessments":[assessment]}
    record = {"datalink_id":accession,"metadata_repository":"geo","publications":[{"pmid":"1","publication_text_ref":"1"}],
              "accession_metadata":{"series":{"iid":accession,"overall_design":quote}}}
    doc=AtlasDocumentAdapter().assemble({"accessions":[record],"publication_texts":{"1":{"agentic_curator":review}}},
        atlas_metadata={"title":"test"},run_id="test",created_at="today",theme="human-fibrosis-transcriptomics/v1",
        config={"thematic_review":True},run_status=RunStatus.COMPLETE)
    counts=AtlasDocumentService.summary(AtlasDocument.from_mapping(doc.to_mapping()),None)["dataset_review_counts"]
    assert counts["validated_relevant"] == 0
    assert counts["uncertain"] == 1
