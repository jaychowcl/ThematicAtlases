from xml.etree import ElementTree as ET
from unittest.mock import Mock
import json

from ThematicAtlases.integrations.conversion import MetadataConversionAdapter
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from meta_standards_converter.sources.insdc import INSDCWebfetcher
from meta_standards_converter.metadata.enrichment import MINiMLEnricher
from support.metadata_conversion import outcome


def test_request_is_durable_with_owner_before_the_http_call(tmp_path):
    store = CheckpointStore(tmp_path/'atlas_run.sqlite3')
    fetch = INSDCWebfetcher()
    fetch.fetch_sra_xml = Mock(return_value=ET.fromstring('<ROOT><EXPERIMENT_PACKAGE><EXPERIMENT accession="SRX1"/><RUN_SET><RUN accession="SRR1"/></RUN_SET></EXPERIMENT_PACKAGE></ROOT>'))
    observations = []
    def http(accession):
        with store._connection() as db:
            row = db.execute('SELECT * FROM ena_file_intents').fetchone()
            observations.append(dict(row))
        return []
    fetch.fetch_ena_file_report = http
    class Source:
        def convert(self,*args,**kwargs):
            batch = outcome('GSE1')
            data = batch.items[0].payload[0]
            data['sample'] = [{'iid':'GSM1','relation':[{'type':'SRA','target':'SRX1'}]}]
            MINiMLEnricher(insdc_fetcher=fetch).enrich_sra(data)
            return batch
    a = MetadataConversionAdapter('geo',converter=Source())
    a.collect([{'datalink_id':'GSE1'}],store)
    saved = store.get('metadata_conversion','geo:GSE1',summary=True)
    assert len(observations) == 1
    row = observations[0]
    assert (row['owner'],row['study_key'],row['source_study'],row['sample'],row['accession']) == (
        saved['storage_attempt'],'geo:GSE1','GSE1','GSM1','SRX1')
    assert json.loads(row['runs']) == ['SRR1']
    assert json.loads(row['request'])['fields'] == ['run_accession','fastq_ftp','fastq_md5','fastq_bytes']
