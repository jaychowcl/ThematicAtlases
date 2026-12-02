from agentic_curator.curators.thematic_reviewer import fibrosis_policy as p
from ThematicAtlases.publication.adapter import AtlasDocumentAdapter
from ThematicAtlases.publication.documents import AtlasDocumentService
from ThematicAtlases.domain.atlas import AtlasDocument, RunStatus

def test_newly_evidenced_cohort_and_uncertain_paper_round_trip():
    acc='GSE38958'
    quote='A total of 45 healthy controls and 70 IPF patients were included in the microarray analysis.'
    pkg={'series':{'iid':acc,'overall_design':quote}}
    v=p.project(acc,pkg)['passages'][0]
    evidence=dict(source_kind='metadata',source_id=v['source_id'],quote=quote)
    criteria=[dict(criterion_id=k,status='meets',evidence=evidence) for k in p.CRITERIA]
    a=dict(accession=acc,decision='qualifies',reason='study design',confidence='high',exclusion_basis='none',criteria=criteria)
    review={'judgement':'relevant','reasoning':'study design','confidence':'high','review_status':'completed',
            'criteria':[{'id':k,'description':v} for k,v in p.CRITERIA.items()],'accession_assessments':[a],
            'evidence_contract_version':4}
    row={'datalink_id':acc,'accession_metadata':pkg,'metadata_status':'available','metadata_conversion':{'outcome':{'completeness':'complete','validation':'valid'}},'publications':[{'pmid':'1'}]}
    doc=AtlasDocumentAdapter().assemble({'accessions':[row],'publication_texts':{'1':{'agentic_curator':review}}},
        atlas_metadata={'title':'test'},run_id='test',created_at='today',theme=p.POLICY,config={'thematic_review':True},
        run_status=RunStatus.COMPLETE)
    roundtrip=AtlasDocument.from_mapping(doc.to_mapping())
    assert list(roundtrip.datasets[0].publication_review_status.values())==['validated_relevant']
    s=AtlasDocumentService.summary(roundtrip,None)
    assert s['dataset_review_counts']['validated_relevant']==1 and s['association_review_counts']['validated_relevant']==1
