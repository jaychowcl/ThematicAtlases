"""Serial, owner-checked repair of missing collection evidence on the normal study worker."""
from copy import deepcopy
import hashlib
import os
import json
import time
from uuid import uuid4

from meta_standards_converter.converters.unified.repair import _sample, _study, _owns_publication, apply_operation
from meta_standards_converter.metadata.collection_evidence import assess, citation_missing, present
from meta_standards_converter.sources.insdc import file_report_request
from . import collection_evidence, conversion_blocks as blocks
from .conversion_records import package_header
from .ena_repairs import _copy_stream, _merge


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _operation(gap):
    if gap['operation'] == 'publication_lookup':
        return 'article'
    if gap.get('runs') and gap['missing'] == ['fastq_files']:
        return 'files'
    return 'runs'


def _fetch(adapter, converter, gap):
    op, identifier = _operation(gap), gap['identifier']
    if op == 'article':
        from meta_standards_converter.sources.pubmed import PubmedWebFetcher
        return PubmedWebFetcher(resource_profile=adapter.profile).article_fields(identifier)
    if op == 'files':
        response = converter.retry_ena_file_report(file_report_request(identifier),gap['runs'],resource_profile=adapter.profile)
        return {'provider':'ena','identifier':identifier,'files':response,'source_sha256':_digest(response)}
    response = converter.retry_preparation_operation(gap,resource_profile=adapter.profile)
    return {'provider':'sra','identifier':identifier,**response,'source_sha256':_digest(response)}


def _local(store, key, gap):
    """Recover only exact identifiers and owners from current saved attempts."""
    ident = gap['identifier']
    with store._connection() as db:
        db.execute('BEGIN')
        if _operation(gap) == 'article':
            values, paths, dois = {}, {}, set()
            rows = db.execute("""SELECT c.study,c.attempt,c.path,c.citation,c.digest FROM collection_citation_sources c
                JOIN study_collection_evidence e ON e.study=c.study AND e.attempt=c.attempt WHERE c.pmid=? ORDER BY c.study,c.path""",(ident,))
            for study, attempt, path, raw, digest in rows:
                citation = json.loads(raw)
                if citation.get('doi'):
                    dois.add(citation['doi'].casefold().strip())
                if len(dois)>1:
                    return None
                for field in gap['missing']:
                    value = citation.get(field)
                    if not present(value):
                        continue
                    if field in values and value != values[field]:
                        return None
                    values[field] = value
                    paths[field] = dict(study=study,attempt=attempt,path=path+'/'+field,sha256=digest)
            column = db.execute("""SELECT json_extract(payload,'$.publication.pmid'),json_extract(payload,'$.publication.doi'),
                json_extract(payload,'$.publication.title'),json_extract(payload,'$.publication.authorString')
                FROM checkpoint_items WHERE stage='publication_text' AND item_key=?""",('MED:'+ident,)).fetchone()
            if column and str(column[0])==ident:
                paper = dict(zip(('doi','title','author_list'),column[1:]))
                if paper['doi'] and dois and paper['doi'].strip().casefold() not in dois:
                    return None
                for field in gap['missing']:
                    if field not in values and present(paper.get(field)):
                        values[field] = paper[field]
                        source_field = 'authorString' if field=='author_list' else field
                        paths[field] = dict(key='MED:'+ident,path='/publication/'+source_field,sha256=_digest(paper[field]))
            if values:
                return dict(provider='saved_pubmed',identifier=ident,values=values,paths=paths,source_sha256=_digest(paths))
            return None
        if _operation(gap) != 'files':
            return None
        found, witnesses = {}, []
        sources = db.execute("""SELECT p.study,p.attempt,p.idx,i.rowid,json_extract(i.payload,'$._storage')
            FROM collection_package_sources p JOIN study_collection_evidence e ON e.study=p.study AND e.attempt=p.attempt
            JOIN checkpoint_items i ON i.stage='metadata_conversion' AND i.item_key=p.study
            WHERE p.dataset=? AND p.study!=? ORDER BY p.study,p.idx""",(gap['dataset'],key)).fetchall()
        for study, attempt, index, rowid, fmt in sources:
            if fmt == blocks.FORMAT:
                members = collection_evidence._items(db,attempt,'package/'+str(index),'sample.item')
            else:
                members = (json.loads(r[0]) for r in db.execute("""SELECT j.value FROM checkpoint_items i,
                    json_each(i.payload,?) j WHERE i.rowid=?""",(f'$.packages[{index}].sample',rowid)))
            for sample in members:
                if not _sample({'sample':[sample]},gap['sample'],ident):
                    continue
                for row in sample.get('sra_run') or ():
                    run, files = row.get('run'), row.get('fastq_files')
                    if run in gap['runs'] and files and all(f.get('uri') for f in files):
                        if run in found and found[run] != files:
                            return None
                        found[run] = files
                        witnesses.append(dict(study=study,attempt=attempt,index=index,sample=gap['sample'],run=run))
        if found and set(found) == set(gap['runs']):
            return dict(provider='saved_ena',identifier=ident,files=found,paths=witnesses,source_sha256=_digest(found))


def _response(store, key, gap, fetch):
    source = _local(store,key,gap)
    if source:
        return source, 'received', 0, ''
    query = _canonical([_operation(gap),gap['identifier'],gap.get('runs',[]) if _operation(gap)=='files' else []])
    with store.item_lock('collection_source', _digest(query)):
        with store._connection() as db:
            row = db.execute('SELECT state,tries,due,receipt,reason FROM collection_source_responses WHERE query=?',(query,)).fetchone()
            if row and row[0]=='received':
                return blocks.read_json(db,row[3],'source'),'received',0,''
            if row and (row[0]=='unresolved' or row[2]>time.time()):
                return None,row[0],row[2],row[4]
        tries = (row[1] if row else 0) + 1
        try:
            result = fetch(gap)
        except Exception as exc:
            from meta_standards_converter.converters.unified.outcomes import failure
            cause, after = failure(exc,stage='retrieval',provider=_operation(gap),item_id=gap['identifier'])
            deferred = cause.error_type == 'HostRequestCooldownDeferred'
            if deferred:
                tries -= 1
            state = 'pending' if (deferred or cause.retry_category.value == 'retryable') and tries < 3 else 'unresolved'
            delay = 60 if deferred else 3600*tries
            due = max(after or 0,time.time()+delay) if state=='pending' else 0
            reason = _canonical(cause.to_dict())
            with store._connection() as db:
                db.execute('INSERT OR REPLACE INTO collection_source_responses VALUES(?,?,?,?,NULL,?)',(query,state,tries,due,reason))
            return None,state,due,reason
        with store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            receipt=uuid4().hex
            blocks.write_json(db,receipt,'source',result)
            db.execute("INSERT OR REPLACE INTO collection_source_responses VALUES(?,'received',?,0,?,NULL)",(query,tries,receipt))
        return result,'received',0,''


def _patch(package, outcome, gap, source):
    dataset, ident = gap['dataset'],gap['identifier']
    if _study([package],dataset) is None or source.get('identifier') != ident:
        raise ValueError('Source or series identity changed')
    if not source.get('source_sha256') or len(source['source_sha256']) != 64:
        raise ValueError('Missing source identity')
    op = _operation(gap)
    if op == 'article':
        series = package['series']
        if not _owns_publication(series,'pubmed_id',ident):
            raise ValueError('PMID no longer belongs to the series')
        entries = series.setdefault('pubmed_publication',[])
        targets = [c for c in entries if str(c.get('pubmed_id') or '')==ident]
        if not targets:
            targets = [{'pubmed_id':ident}]
            entries.extend(targets)
        changed = set()
        for c in targets:
            if c.get('doi') and source['values'].get('doi') and c['doi'].casefold()!=source['values']['doi'].casefold():
                raise ValueError('Conflicting DOI for saved PMID')
            for field,value in source['values'].items():
                if field in gap['missing'] and source['paths'].get(field) and present(value) and not present(c.get(field)):
                    c[field] = value
                    changed.add(field)
        if not changed:
            raise ValueError('Exact article did not supply the missing fields')
        missing = sorted({field for c in targets for field in citation_missing(c)})
    else:
        owner = _sample(package,gap['sample'],ident)
        if owner is None:
            raise ValueError('Run lookup has no unique series and sample owner')
        if op == 'files':
            if set(source['files']) != set(gap['runs']):
                raise ValueError('File report has different run identities')
            _merge(package,[dict(sample=gap['sample'],runs=gap['runs'])],source['files'])
        else:
            apply_operation([package],gap,source)
        missing = []
    for row in outcome.get('preparation') or ():
        if (row.get('operation')==gap['operation'] and row.get('dataset')==dataset and
            str(row.get('identifier'))==ident and (op=='article' or row.get('entity_id')==gap['sample'])):
            row.update(status='incomplete' if missing else 'complete',missing_fields=missing)
            row['collection_source'] = {k:source[k] for k in ('provider','identifier','source_sha256','paths') if k in source}
            if op=='runs':
                row['returned_runs'] = sorted({r['run'] for r in source['runs']})
    remaining = [r for r in assess([package],outcome)['gaps'] if r.get('identifier')==ident and
                 r.get('dataset')==dataset and r.get('sample')==gap['sample'] and r.get('operation')==gap['operation']]
    if any(set(gap['missing']) <= set(row.get('missing',())) for row in remaining):
        raise ValueError('Verified response supplied no missing evidence for the exact owner')
    return {'dataset':dataset,'sample':gap['sample'],'identifier':ident,'operation':gap['operation'],
            'source':{k:source[k] for k in ('provider','identifier','source_sha256','paths') if k in source}}


def _settle_partial(outcome, dataset, *, blocked):
    if blocked or outcome.get('completeness') != 'partial':
        return
    from .preparation_repairs import _reconcile
    _reconcile(outcome,set(),{dataset})


def _archived_failure(db, attempt):
    # Historical diagnostic references can share the same warning pool. Keeping
    # ambiguous source failures on hold preserves their evidence for triage.
    tail = b''
    for block in blocks.read_blocks(db,attempt,'warnings'):
        data = tail + block
        if b'"source_partial"' in data or b'"source_failed"' in data:
            return True
        tail = data[-32:]
    return False


class RepairMemoryDeferred(ValueError):
    """The current headroom cannot safely hold this package."""


def _admit(size, profile):
    from ThematicAtlases.integrations.study_scheduling import memory_headroom
    # Account for the decoded tree, source bytes, schema validation and fresh serialization.
    budget = min(profile.max_in_memory_matrix_bytes, memory_headroom() * profile.available_memory_fraction)
    if 8 * size > budget:
        raise RepairMemoryDeferred('Insufficient memory headroom to validate the selected package for repair')


def _patch_group(package, outcome, entries):
    """Isolate a rejected operation while applying the rest to one decoded package."""
    witnesses, rejected = [], []
    for gap, source in entries:
        op = _operation(gap)
        owner = _sample(package,gap['sample'],gap['identifier']) if op != 'article' else None
        part = dict(series=dict(package['series']), sample=[deepcopy(owner)] if owner else [])
        part['series']['pubmed_publication'] = deepcopy(package['series'].get('pubmed_publication',[]))
        receipts = [row for row in outcome.get('preparation',[]) if row.get('operation')==gap['operation']
                    and row.get('dataset')==gap['dataset'] and str(row.get('identifier'))==gap['identifier']
                    and (op=='article' or row.get('entity_id')==gap['sample'])]
        local = dict(outcome,preparation=deepcopy(receipts))
        try:
            witness = _patch(part, local, gap, source)
        except ValueError as exc:
            rejected.append((str(exc)[:500], _canonical(gap)))
            continue
        if op=='article':
            package['series']['pubmed_publication'] = part['series']['pubmed_publication']
        else:
            owner.update(part['sample'][0])
        for original, updated in zip(receipts,local['preparation']):
            original.update(updated)
        witnesses.append(witness)
    return witnesses, rejected


def _replace(store, key, old, entries, adapter):
    from meta_standards_converter.miniml import MINiMLCodec
    saved=store.get('metadata_conversion',key,summary=True)
    if not saved or (saved.get('storage_attempt') or saved.get('legacy_version'))!=old:
        raise ValueError('Study attempt changed')
    gap = entries[0][0]
    new=uuid4().hex
    fields=dict(attempt_id=new,input_hash=adapter.input_hash,settings=adapter.settings,retry_trigger='collection_evidence')
    with store._connection() as db:
        targets=list(db.execute('SELECT idx FROM collection_package_sources WHERE study=? AND attempt=? AND dataset=?',(key,old,gap['dataset'])))
        if len(targets)!=1:
            raise ValueError('Series ownership is absent or ambiguous')
        index=targets[0][0]
        if saved.get('storage_attempt'):
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT * FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?",(key,)).fetchone()
            marker=json.loads(row['payload'])
            if marker.get('attempt')!=old:
                raise ValueError('Study attempt changed before commit')
            name='package/'+str(index)
            size=db.execute('SELECT size FROM checkpoint_streams WHERE attempt=? AND stream=?',(old,name)).fetchone()[0]
            _admit(size,adapter.profile)
            package=blocks.read_json(db,old,name)
            layout=blocks.read_json(db,old,'layout')
            body=layout['body']
            witnesses, rejected = _patch_group(package,body['outcome'],entries)
            if not witnesses:
                return old, rejected
            MINiMLCodec().decode(package,strict=True)
            if body['outcome'].get('completeness') == 'partial':
                _settle_partial(body['outcome'],gap['dataset'],blocked=body.get('last_failure') or
                                marker.get('has_provider_retry') or _archived_failure(db,old))
            body.update(fields)
            body.setdefault('collection_repairs',[]).extend(dict(prior_attempt=old,**w) for w in witnesses)
            for stream, in db.execute('SELECT stream FROM checkpoint_streams WHERE attempt=?',(old,)).fetchall():
                if stream==name:
                    blocks.write_json(db,new,name,package)
                elif stream=='layout':
                    blocks.write_json(db,new,'layout',layout)
                else:
                    _copy_stream(db,old,new,stream)
            marker.update(attempt=new,input_hash=adapter.input_hash,completeness=body['outcome']['completeness'])
            columns={k:row[k] for k in ('error','error_type','failure_category')}
            for k in marker.get('external_columns',()):
                columns[k]=f'checkpoint:{new}/{k}'
            store._put_row(db,'metadata_conversion',key,row['ordinal'],row['status'],store._json(marker),**columns)
            return new, rejected
        size=db.execute("SELECT length(CAST(payload AS BLOB)) FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?",(key,)).fetchone()[0]
        _admit(size,adapter.profile)
    durable=store.get('metadata_conversion',key)
    payload=durable['payload']
    packages=payload.pop('packages')
    outcome=payload.pop('outcome')
    witnesses, rejected = _patch_group(packages[index],outcome,entries)
    if not witnesses:
        return old, rejected
    MINiMLCodec().decode(packages[index],strict=True)
    _settle_partial(outcome,gap['dataset'],blocked=payload.get('last_failure') or saved.get('has_provider_retry'))
    payload.update(fields)
    payload.setdefault('collection_repairs',[]).extend(dict(prior_attempt=old,**w) for w in witnesses)
    last=payload.pop('last_failure',blocks.ABSENT)
    store.put_conversion(key,durable['ordinal'],durable['status'],packages=packages,outcome=outcome,last_failure=last,
        fields=payload,storage_attempt=new,expected_attempt=old,package_headers=[package_header(p) for p in packages])
    return new, rejected


def step(store, adapter, converter, *, study=None, fetch=None):
    """Resolve a bounded set of due operations belonging to one study attempt and package."""
    with store._connection() as db:
        if not collection_evidence.enabled(db):
            return False
        row=db.execute("""SELECT j.study,j.attempt,j.job FROM collection_repair_jobs j
            JOIN study_collection_evidence e ON j.study=e.study AND j.attempt=e.attempt
            LEFT JOIN checkpoint_items s ON s.stage='species_screen' AND s.item_key=j.study
            WHERE j.state='pending' AND j.due<=? AND coalesce(json_extract(s.payload,'$.disposition'),'')!='excluded'
            AND (? IS NULL OR j.study=?) ORDER BY j.due,j.rowid LIMIT 1""",(time.time(),study,study)).fetchone()
    if not row:
        return False
    key, old, raw=row
    with store.item_lock('metadata_conversion',key):
        limit = min(32, max(1, int(os.environ.get('TA_COLLECTION_REPAIR_BATCH','1'))))
        with store._connection() as db:
            jobs = db.execute("""SELECT job FROM collection_repair_jobs WHERE study=? AND attempt=?
                AND json_extract(job,'$.dataset')=? AND state='pending' AND due<=? ORDER BY due,rowid LIMIT ?""",
                (key,old,json.loads(raw)['dataset'],time.time(),limit)).fetchall()
        if not jobs:
            return True
        from .repair_fetch import batched_fetch
        request = fetch or batched_fetch(store, key, old, [json.loads(j[0]) for j in jobs], adapter, converter)
        entries = []
        for (job,) in jobs:
            gap=json.loads(job)
            response,state,due,reason = _response(store,key,gap,request)
            if response is not None:
                entries.append((gap,response))
            else:
                with store._connection() as db:
                    db.execute('UPDATE collection_repair_jobs SET state=?,due=?,reason=? WHERE study=? AND attempt=? AND job=?',
                               (state,due,reason,key,old,job))
        if entries:
            _commit_responses(store,key,old,entries,adapter)
    return True


def _commit_responses(store, key, attempt, entries, adapter):
    """Split a failed aggregate validation to preserve independent operation outcomes."""
    try:
        new, rejected = _replace(store,key,attempt,entries,adapter)
        state, due = 'unresolved', 0
    except RepairMemoryDeferred as exc:
        new, state, due = attempt, 'pending', time.time()+300
        rejected = [(str(exc),_canonical(gap)) for gap,_ in entries]
    except ValueError as exc:
        current=store.get('metadata_conversion',key,summary=True) or {}
        if (current.get('storage_attempt') or current.get('legacy_version')) != attempt:
            return attempt
        if len(entries)>1:
            split=len(entries)//2
            updated=_commit_responses(store,key,attempt,entries[:split],adapter)
            return _commit_responses(store,key,updated,entries[split:],adapter)
        new, state, due = attempt, 'unresolved', 0
        rejected = [(str(exc)[:500],_canonical(entries[0][0]))]
    if rejected:
        with store._connection() as db:
            db.executemany("""UPDATE collection_repair_jobs SET state=?,due=?,reason=?
                WHERE study=? AND attempt=? AND job=?""",
                ((state,due,reason,key,new,job) for reason,job in rejected))
    return new
