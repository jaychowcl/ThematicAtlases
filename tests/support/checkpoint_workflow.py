"""Shared builders for checkpoint workflow."""


from ThematicAtlases.atlas import Atlas
from ThematicAtlases.integrations.europe_pmc import EuropePMCWrapper
from ThematicAtlases.integrations.geo import GEOWrapper
from ThematicAtlases.filterer import PublicationTextReviewer
from ThematicAtlases.harmonizer import AtlasHarmonizer

from support.metadata_conversion import Converter, outcome
from support.workflow_status import SUCCESS_STATUS


class EmptyGraph:
    def discover(self, publications, checkpoint_store=None, cached_only=False, **kwargs):
        if checkpoint_store is not None and not cached_only:
            for p in publications:
                if not checkpoint_store.get('pubmed_gds_links', p['pmid']):
                    checkpoint_store.put('pubmed_gds_links',p['pmid'],0,'no_data',payload={'target_uids':[]})
        return []


class EPMC(EuropePMCWrapper):
    def __init__(self, *, empty=False):
        super().__init__(request_delay=0, link_graph_provider=EmptyGraph())
        self.calls=[]
        self.empty=empty
    def _search(self,query,cursor):
        self.calls.append('search')
        return {'hitCount':0 if self.empty else 1,'resultList':{'result':[] if self.empty else [
            {'id':'1','source':'MED','pmid':'1','pmcid':'PMC1','isOpenAccess':'Y','title':'Fibrosis','abstractText':'GSE1'}]}}
    def _datalinks(self,source,epmc_id):
        self.calls.append('datalinks')
        return {}
    def _full_text_xml(self,epmc_id):
        self.calls.append('text')
        return '<article><body><p>Fibrosis GSE1</p></body></article>'


class Reviewer:
    def __init__(self): self.calls=0
    def review_relevancy(self,**kwargs):
        self.calls+=1
        return {'strategy':kwargs['strategy'],'judgement':'relevant','evidences':['Fibrosis'],
            'reasoning':'Study','confidence':'high','accessions_to_remove':[]}


class Harmonizer:
    def __init__(self): self.calls=0
    def harmonize_miniml_json(self,**kwargs):
        self.calls+=1
        return {'contract_version':'2.0','status':SUCCESS_STATUS,'miniml_json':kwargs['miniml_json']}


class Credentials:
    def check(self): pass


def components(*, partial=False, empty=False):
    epmc=EPMC(empty=empty)
    converter=Converter(outcome('GSE1',partial=partial))
    reviewer=Reviewer()
    harmonizer=Harmonizer()
    atlas=Atlas(metadata={}, epmc_wrapper_factory=lambda:epmc,
        metadata_handlers={'geo':lambda:GEOWrapper(converter=converter)},
        credential_checker=Credentials(),
        publication_text_reviewer=PublicationTextReviewer(reviewer_factory=lambda:reviewer),
        harmonizer=AtlasHarmonizer(ontology_harmonizer=harmonizer,credential_checker=Credentials()))
    return atlas,epmc,converter,reviewer,harmonizer
