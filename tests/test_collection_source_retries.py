import time
from unittest.mock import Mock
from ThematicAtlases.runtime.collection_evidence import schema
from ThematicAtlases.runtime.collection_repairs import _response
from ThematicAtlases.runtime.checkpoint import CheckpointStore
from meta_standards_converter.helpers.request_helper import HostRequestCooldownDeferred


def test_cooldown_issues_no_second_request_and_does_not_exhaust_real_retries(tmp_path):
    store=CheckpointStore(tmp_path/'atlas_run.sqlite3')
    with store._connection() as db: schema(db)
    gap=dict(operation="publication_lookup",dataset="GSE1",sample="",identifier="99",missing=["status"])
    fetch=Mock(side_effect=HostRequestCooldownDeferred("ncbi_eutils",time.time()+7200))
    assert _response(store,"geo:GSE1",gap,fetch)[1]=='pending'
    assert _response(store,"geo:GSE2",gap,fetch)[1]=='pending' and fetch.call_count==1
    with store._connection() as db:
        assert db.execute('SELECT tries FROM collection_source_responses').fetchone()[0]==0
    fetch.side_effect=TimeoutError()
    for i in range(3):
        with store._connection() as db: db.execute('UPDATE collection_source_responses SET due=0')
        state=_response(store,"geo:GSE1",gap,fetch)[1]
        assert state==('unresolved' if i==2 else 'pending')
    assert _response(store,"geo:GSE2",gap,fetch)[1]=='unresolved' and fetch.call_count==4
