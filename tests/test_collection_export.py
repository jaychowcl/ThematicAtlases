from agentic_curator.curators.thematic_reviewer import fibrosis_policy
from ThematicAtlases.domain.atlas import AtlasDocument, RunStatus
from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
from ThematicAtlases.publication.documents import AtlasDocumentService


def test_one_unresolved_link_holds_paper_across_all_studies_and_roundtrip():
    review = dict(review_status="completed",judgement="relevant",confidence="high",reasoning="evidence",
                  criteria=[],accession_assessments=[])
    rows=[dict(datalink_id=acc,accession_metadata={"series":{"iid":acc}},metadata_status="available",
               collection_evidence={"state":state},metadata_conversion={"outcome":{"completeness":"complete","validation":"valid"}},
               publications=[{"pmid":"1","agentic_curator":review}]) for acc,state in [("GSE1","complete"),("GSE2","repairable")]]
    doc=AtlasDocumentAdapter().assemble({"accessions":rows,"publication_texts":{}},atlas_metadata={"title":"Test"},
        run_id="test",created_at="today",theme=fibrosis_policy.POLICY,config={"thematic_review":True},run_status=RunStatus.COMPLETE)
    restored=AtlasDocument.from_mapping(doc.to_mapping())
    counts=AtlasDocumentService.summary(restored,None)["association_review_counts"]
    assert counts["unreviewed"]==2 and counts["validated_relevant"]==0
    assert restored.publications[0].review is None and restored.run.status==RunStatus.PARTIAL
