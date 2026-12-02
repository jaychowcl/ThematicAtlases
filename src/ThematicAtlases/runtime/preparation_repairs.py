"""Attempt-bound recovery of individually identified SRA, GEO family and citation operations."""
from collections import defaultdict
import hashlib
import json
import time
from uuid import uuid4

from meta_standards_converter.converters.unified.repair import requests_for, apply_operation
from meta_standards_converter.miniml import MINiMLCodec
from ThematicAtlases.runtime import conversion_blocks as blocks
from ThematicAtlases.runtime.conversion_records import package_header


def _response(store, attempt, request, fetch):
    query = {key:request[key] for key in ('operation','identifier','kind')}
    identifier = hashlib.sha256(json.dumps(query,sort_keys=True).encode()).hexdigest()
    key = f'preparation_repair/{attempt}/{identifier}'
    record = store.get_meta(key) or {}
    if record.get('response'):
        with store._connection() as db:
            return blocks.read_json(db,record['response'],'response')
    if record.get('due',0) > time.time():
        return None
    try:
        response = fetch(request)
    except Exception as error:
        from meta_standards_converter.converters.unified.outcomes import failure
        cause, retry_at = failure(error,stage='retrieval',provider=request['operation'],item_id=request['identifier'])
        store.set_meta(key,{'due':max(retry_at or 0,time.time()+3600),'error':cause.to_dict()})
        return None
    receipt = uuid4().hex
    with store._connection() as db:
        db.execute('BEGIN IMMEDIATE')
        blocks.write_json(db,receipt,'response',response)
        db.execute("INSERT OR REPLACE INTO checkpoint_meta(key,value) VALUES(?,?)",
                   (key,json.dumps({'response':receipt,'query':query})))
    return response


def _reconcile(outcome, recovered, touched):
    prep = outcome['preparation']
    unresolved = {'failed','partial','empty','incomplete','attempted'}
    for row in prep:
        if row.get('operation') == 'standard' and row.get('dataset') in touched and row.get('status')=='partial':
            leaves = [r for r in prep if r.get('dataset') == row['dataset'] and r.get('operation') in ('publication_lookup','run_lookup')]
            if leaves and all(r.get('status') in ('complete','not_found') for r in leaves):
                row.update(status='completed', reason='preparation_repaired')
    for diag in outcome.get('diagnostics',()):
        code = diag.get('correlation_id') or (diag.get('provider_issue') or {}).get('error',{}).get('correlation_id')
        if code in recovered and diag.get('code') == 'source_partial':
            diag.update(code='provider_recovered',severity='info',message='Targeted preparation operation recovered')
    pending = [r for r in prep if r.get('operation')!='provider_issue_summary' and
               (r.get('status') in unresolved or r.get('reason')=='metadata_budget_exhausted')]
    remaining = any(d.get('code') in ('source_partial','source_failed') for d in outcome.get('diagnostics',()))
    if not pending and not remaining and outcome.get('validation')=='valid' and not outcome.get('error'):
        outcome.update(status='complete',completeness='complete',publication='not_requested')
    for dataset in touched:
        state = (outcome.get('dataset_outcomes') or {}).get(dataset)
        if state and state.get('history'):
            latest = dict(state['history'][-1]['status'])
            if outcome['completeness']=='complete':
                latest.update(completeness='complete',publication='publishable')
            state['history'].append({'stage':'msc.preparation_repair','status':latest,'diagnostics':[]})


def repair(store, key, saved, adapter, converter):
    """The caller owns the study lock. Durable responses can be reused after interruption."""
    origin = saved.get('storage_attempt')
    if not origin:
        return False
    with store._connection() as db:
        layout = blocks.read_json(db,origin,'layout')['body']
    if not any(r.get('status') in ('failed','empty','incomplete') and
               (r.get('correlation_id') or r.get('recovery')) for r in (layout.get('outcome') or {}).get('preparation',())):
        return False
    durable = store.get('metadata_conversion',key)
    payload = durable['payload']
    packages = payload.get('packages') or []
    outcome = payload.get('outcome') or {}
    requests = requests_for(packages,outcome)
    if not requests:
        return False
    origin_group=payload.get('preparation_repair_origin') or origin
    completed=defaultdict(list)
    pending=defaultdict(list)
    for request in requests:
        response=_response(store,origin_group,request,
            lambda job:converter.retry_preparation_operation(job,resource_profile=adapter.profile))
        if response is None:
            pending[request['correlation']].append(request)
            continue
        try:
            apply_operation(packages,request,response)
        except ValueError as error:
            # Ownership or schema conflicts leave the current attempt authoritative.
            store.set_meta(f'preparation_conflict/{origin}/{request["index"]}',{'reason':str(error)[:200]})
            return True
        row=outcome['preparation'][request['index']]
        row.update(status='completed' if request['operation']=='study_expansion' else 'complete',message=None)
        if request['operation']=='run_lookup':
            row['returned_runs'] = sorted({run['run'] for run in response['runs']})
        if request['operation']=='study_expansion':
            outcome['preparation'].extend(response['preparation'])
            outcome.setdefault('dataset_outcomes',{}).update(response['outcome'])
            outcome['dataset_ids'] = list(dict.fromkeys([*outcome.get('dataset_ids',()),request['identifier']]))
        completed[request['correlation']].append(request)
    if not completed:
        return True
    touched={r['dataset'] for rows in completed.values() for r in rows}
    for package in packages:
        MINiMLCodec().decode(package,strict=True)
    unsettled = {r.get('correlation_id') for r in outcome['preparation'] if r.get('status') in ('failed','incomplete','empty')}
    _reconcile(outcome,completed.keys()-pending.keys()-unsettled,touched)
    fields={k:v for k,v in payload.items() if k not in {'packages','outcome','last_failure'}}
    attempt=uuid4().hex
    fields.update(input_hash=adapter.input_hash,settings=adapter.settings,attempt_id=attempt,
                  retry_trigger='preparation_recovery',preparation_repair_origin=origin_group)
    fields.setdefault('preparation_repairs',[]).append({'prior_attempt':origin,
        'operations':[r for rows in completed.values() for r in rows]})
    store.put_conversion(key,durable['ordinal'],'available',packages=packages,outcome=outcome,
        fields=fields,storage_attempt=attempt,expected_attempt=origin,package_headers=[package_header(p) for p in packages])
    return True
