"""Attempt-bound ENA file inventory recovery for validated conversion packages."""
from collections import defaultdict
import json
import time
from uuid import uuid4

from meta_standards_converter.sources.insdc import file_report_request
from . import conversion_blocks as blocks


class BindingConflict(ValueError):
    """The saved file identity conflicts with the verified provider response."""


def record_intent(store, key, owner, request, study, sample, runs):
    with store._connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ena_file_intents(
            owner TEXT, study_key TEXT NOT NULL, accession TEXT, source_study TEXT, sample TEXT,
            request TEXT NOT NULL, runs TEXT NOT NULL, PRIMARY KEY(owner,accession,source_study,sample))""")
        db.execute("INSERT OR IGNORE INTO ena_file_intents VALUES(?,?,?,?,?,?,?)",
                   (owner,key,request['accession'],study,sample,json.dumps(request),json.dumps(runs)))


def _tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ena_file_requests(
        origin TEXT, accession TEXT, study_key TEXT NOT NULL, descriptor TEXT NOT NULL,
        targets TEXT NOT NULL, causes TEXT NOT NULL, state TEXT NOT NULL,
        due REAL NOT NULL, response TEXT, last_error TEXT, PRIMARY KEY(origin,accession))""")
    db.execute("CREATE TABLE IF NOT EXISTS ena_host_cooldown(host TEXT PRIMARY KEY, until REAL NOT NULL)")


def _cooldown(db, until):
    if until:
        db.execute("""INSERT INTO ena_host_cooldown VALUES('ena_portal',?)
            ON CONFLICT(host) DO UPDATE SET until=max(until,excluded.until)""",(until,))


def register(db, key, marker, packages):
    if not marker['has_provider_retry'] or not marker['package_count']:
        return
    origin = marker['attempt']
    issues = blocks.read_json(db, origin, 'issues')
    requests = defaultdict(list)
    for issue in issues:
        descriptor = issue.get('request') or {}
        accession = descriptor.get('accession')
        if accession and issue['error'].get('provider') == 'ena' and descriptor == file_report_request(accession):
            requests[accession].append(issue)
    if not requests:
        return
    _tables(db)
    layout = blocks.read_json(db,origin,'layout')
    outcome = layout['body'].get('outcome') or {}
    if outcome.get('validation') != 'valid' or layout['body'].get('last_failure'):
        return
    targets = defaultdict(lambda:defaultdict(set))
    by_identity = defaultdict(list)
    for i,p in enumerate(packages):
        series = p.get('series') or {}
        for identity in {series.get('iid'), *(v.get('value') for v in series.get('accession',()))} - {None}:
            by_identity[identity].append(i)
    for entry in outcome.get('preparation',()):
        accession, sample = entry.get('identifier'), entry.get('entity_id')
        if entry.get('operation') != 'run_lookup' or accession not in requests or not sample:
            continue
        indexes = by_identity.get(entry.get('dataset'),())
        if len(indexes) == 1:
            targets[accession][indexes[0], sample].update(entry.get('returned_runs') or ())
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='ena_file_intents'").fetchone():
        for accession, study, sample, raw in db.execute(
            "SELECT accession,source_study,sample,runs FROM ena_file_intents WHERE owner=? AND study_key=?",
            (origin,key)):
            indexes = by_identity.get(study,())
            if accession in requests and len(indexes) == 1:
                index = indexes[0]
                expected = set(json.loads(raw))
                rows = [s for s in packages[index].get('sample',()) if s.get('iid') == sample]
                if len(rows) == 1:
                    known = {v.get('run') for v in rows[0].get('sra_run') or ()}
                    targets[accession][index,sample].update(known & expected)
    registered = set()
    for accession, causes in requests.items():
        due = max((issue.get('retry_at') or 0 for issue in causes),default=0)
        _cooldown(db,due)
        owners = [{'package':i,'sample':s,'runs':sorted(runs)} for (i,s),runs in targets[accession].items() if runs]
        if not owners or any(not c['error'].get('correlation_id') for c in causes):
            continue
        db.execute("INSERT INTO ena_file_requests VALUES(?,?,?,?,?,?,'pending',?,NULL,NULL)",
            (origin,accession,key,json.dumps(causes[0]['request']),json.dumps(owners),
             json.dumps([c['error']['correlation_id'] for c in causes]),due))
        marker['ena_origin'] = origin
        registered.update(c['error']['correlation_id'] for c in causes)
    if registered:
        marker['other_provider_retry'] = any(i['error'].get('correlation_id') not in registered for i in issues)


def due_at(db, origin):
    row = db.execute("""SELECT min(CASE WHEN state='received' THEN 0 ELSE max(due,
        coalesce((SELECT until FROM ena_host_cooldown WHERE host='ena_portal'),0)) END)
        FROM ena_file_requests WHERE origin=? AND state IN ('pending','received')""",(origin,)).fetchone()
    return row[0] if row else None


def _merge(package, owners, files):
    from meta_standards_converter.metadata.enrichment import MINiMLEnricher
    from meta_standards_converter.metadata.file_resolution import ena_read_role
    sample_runs = {entry['sample']: set(entry['runs']) for entry in owners}
    matched = set()
    for sample in package.get('sample',()):
        sid = sample.get('iid')
        if sid not in sample_runs:
            continue
        for row in sample.get('sra_run') or ():
            rid = row.get('run')
            if rid not in sample_runs[sid]:
                continue
            if (sid,rid) in matched:
                raise BindingConflict('Duplicate saved ENA run identity')
            matched.add((sid,rid))
            values = [dict(f,**ena_read_role(f,rid,row.get('library_layout'))) for f in files[rid]]
            saved = row.setdefault('fastq_files',[])
            for f in values:
                if any(other.get('uri') == f['uri'] and any(
                    other.get(k) not in (None,'') and str(other[k]).lower() != str(f[k]).lower()
                    for k in ('md5','bytes')) for other in saved):
                    raise BindingConflict('ENA file evidence conflicts with the saved URI')
            MINiMLEnricher._merge_saved_files(saved,values)
    if matched != {(s,r) for s,runs in sample_runs.items() for r in runs}:
        raise BindingConflict('ENA response has no unique saved sample/run target')


def _copy_stream(db, old, new, stream):
    db.execute("""INSERT INTO checkpoint_blocks SELECT ?,stream,number,codec,size,sha256,data
        FROM checkpoint_blocks WHERE attempt=? AND stream=?""",(new,old,stream))
    db.execute("""INSERT INTO checkpoint_streams SELECT ?,stream,blocks,size,sha256
        FROM checkpoint_streams WHERE attempt=? AND stream=?""",(new,old,stream))


def _recover_warnings(db, old, new, causes):
    writer = blocks.BlockWriter(db,new,'warnings')
    tail = b''
    for block in blocks.read_blocks(db,old,'warnings'):
        lines = (tail+block).split(b'\n')
        tail = lines.pop()
        for line in lines:
            if b'"provider_issue"' in line:
                diagnostic = json.loads(line)
                issue = diagnostic.get('provider_issue') or {}
                if (issue.get('error') or {}).get('correlation_id') in causes:
                    diagnostic.update(code='provider_recovered',severity='info',message='ENA file inventory repaired')
                    line = json.dumps(diagnostic,separators=(',',':')).encode()
            writer.write(line+b'\n')
    if tail:
        raise ValueError('Truncated diagnostic stream')
    writer.finish()


def _apply(store, db, key, old, operation):
    row = db.execute("SELECT * FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?",(key,)).fetchone()
    marker = json.loads(row['payload'])
    if marker.get('attempt') != old or marker.get('ena_origin') != operation['origin']:
        raise ValueError('ENA repair attempt has been superseded')
    new, origin, accession = uuid4().hex, operation['origin'],operation['accession']
    targets, causes = json.loads(operation['targets']), set(json.loads(operation['causes']))
    files = blocks.read_json(db,operation['response'],'files')
    layout = blocks.read_json(db,old,'layout')
    issues = [i for i in blocks.read_json(db,old,'issues') if i['error'].get('correlation_id') not in causes]
    by_package = defaultdict(list)
    for t in targets:
        by_package['package/'+str(t['package'])].append(t)
    for stream, in db.execute("SELECT stream FROM checkpoint_streams WHERE attempt=?",(old,)):
        if stream in by_package:
            p = blocks.read_json(db,old,stream)
            _merge(p,by_package[stream],files)
            blocks.write_json(db,new,stream,p)
        elif stream == 'warnings':
            _recover_warnings(db,old,new,causes)
        elif stream not in {'layout','issues'}:
            _copy_stream(db,old,new,stream)
    body = layout['body']
    repairs = body.setdefault('file_report_repairs',[])
    repairs.append({'origin':origin,'request':json.loads(operation['descriptor']),
                    'targets':targets,'correlations':sorted(causes),'response':operation['response']})
    resolved = {c for r in repairs for c in r['correlations']}
    outcome = body['outcome']
    for summary in outcome.get('preparation',()):
        if summary.get('operation') == 'provider_issue_summary' and resolved.issuperset(summary['unresolved']):
            outcome.update(completeness=summary['completeness'],status=summary['status'])
    db.execute("UPDATE ena_file_requests SET state='done',last_error=NULL WHERE origin=? AND accession=?",(origin,accession))
    blocks.write_json(db,new,'layout',layout)
    blocks.write_json(db,new,'issues',issues)
    marker.update(attempt=new,completeness=outcome['completeness'],has_provider_retry=bool(issues),
                  retry_at=max((i.get('retry_at') or 0 for i in issues),default=0))
    if not db.execute("SELECT 1 FROM ena_file_requests WHERE origin=? AND state!='done'",(origin,)).fetchone():
        marker.pop('ena_origin')
        marker.pop('other_provider_retry',None)
    columns = {k:row[k] for k in ('error','error_type','failure_category')}
    for k in marker.get('external_columns',()):
        columns[k] = f'checkpoint:{new}/{k}'
    store._put_row(db,'metadata_conversion',key,row['ordinal'],row['status'],store._json(marker),**columns)
    return new


def repair(store, key, saved, fetch):
    origin, current = saved['ena_origin'],saved['storage_attempt']
    with store._connection() as db:
        ids = [v[0] for v in db.execute("SELECT accession FROM ena_file_requests WHERE origin=? AND state IN ('pending','received') ORDER BY accession",(origin,))]
    for accession in ids:
        with store.item_lock('provider_recovery','ena_portal'):
            with store._connection() as db:
                op = db.execute("SELECT * FROM ena_file_requests WHERE origin=? AND accession=?",(origin,accession)).fetchone()
                if op['state']=='done':
                    continue
                host = db.execute("SELECT until FROM ena_host_cooldown WHERE host='ena_portal'").fetchone()
                if op['state']=='pending' and max(op['due'],host[0] if host else 0)>time.time():
                    continue
            if op['state']=='pending':
                runs = sorted({rid for t in json.loads(op['targets']) for rid in t['runs']})
                try:
                    response = fetch(json.loads(op['descriptor']),runs)
                except Exception as error:
                    from meta_standards_converter.converters.unified.outcomes import failure
                    envelope, until = failure(error,stage='retrieval',provider='ena',item_id=accession)
                    with store._connection() as db:
                        _cooldown(db,until)
                        db.execute("UPDATE ena_file_requests SET due=?,last_error=? WHERE origin=? AND accession=?",
                            (until or time.time()+60,json.dumps(envelope.to_dict()),origin,accession))
                    continue
                with store._connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    receipt = uuid4().hex
                    blocks.write_json(db,receipt,'files',response)
                    db.execute("UPDATE ena_file_requests SET state='received',response=? WHERE origin=? AND accession=?",
                               (receipt,origin,accession))
        try:
            with store._connection() as db:
                db.execute('BEGIN IMMEDIATE')
                op = db.execute("SELECT * FROM ena_file_requests WHERE origin=? AND accession=?",(origin,accession)).fetchone()
                current = _apply(store,db,key,current,op)
        except BindingConflict as exc:
            with store._connection() as db:
                db.execute("UPDATE ena_file_requests SET state='review',last_error=? WHERE origin=? AND accession=?",
                           (str(exc),origin,accession))
