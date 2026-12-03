"""Serial, owner-checked repair of missing collection evidence on the normal study worker."""
import hashlib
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


def _admit(size, profile):
    from ThematicAtlases.integrations.study_scheduling import memory_headroom
    # Account for the decoded tree, source bytes, schema validation and fresh serialization.
    budget = min(profile.max_in_memory_matrix_bytes, memory_headroom() * profile.available_memory_fraction)
    if 8 * size > budget:
        raise ValueError('Insufficient memory headroom to validate the selected package for repair')


def _replace(store, key, old, gap, source, adapter):
    from meta_standards_converter.miniml import MINiMLCodec
    saved=store.get('metadata_conversion',key,summary=True)
    if not saved or (saved.get('storage_attempt') or saved.get('legacy_version'))!=old:
        raise ValueError('Study attempt changed')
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
            witness=_patch(package,body['outcome'],gap,source)
            MINiMLCodec().decode(package,strict=True)
            if body['outcome'].get('completeness') == 'partial':
                _settle_partial(body['outcome'],gap['dataset'],blocked=body.get('last_failure') or
                                marker.get('has_provider_retry') or _archived_failure(db,old))
            body.update(fields)
            body.setdefault('collection_repairs',[]).append(dict(prior_attempt=old,**witness))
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
            return
        size=db.execute("SELECT length(CAST(payload AS BLOB)) FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?",(key,)).fetchone()[0]
        _admit(size,adapter.profile)
    durable=store.get('metadata_conversion',key)
    payload=durable['payload']
    packages=payload.pop('packages')
    outcome=payload.pop('outcome')
    witness=_patch(packages[index],outcome,gap,source)
    MINiMLCodec().decode(packages[index],strict=True)
    _settle_partial(outcome,gap['dataset'],blocked=payload.get('last_failure') or saved.get('has_provider_retry'))
    payload.update(fields)
    payload.setdefault('collection_repairs',[]).append(dict(prior_attempt=old,**witness))
    last=payload.pop('last_failure',blocks.ABSENT)
    store.put_conversion(key,durable['ordinal'],durable['status'],packages=packages,outcome=outcome,last_failure=last,
        fields=payload,storage_attempt=new,expected_attempt=old,package_headers=[package_header(p) for p in packages])


def step(store, adapter, converter, *, study=None, fetch=None):
    """Execute at most one due operation. The caller owns no study or provider lock."""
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
        with store._connection() as db:
            if not db.execute("""SELECT 1 FROM collection_repair_jobs WHERE study=? AND attempt=? AND job=?
                    AND state='pending' AND due<=?""",(key,old,raw,time.time())).fetchone():
                return True
        gap=json.loads(raw)
        response,state,due,reason=_response(store,key,gap,fetch or (lambda g:_fetch(adapter,converter,g)))
        if response is not None:
            try:
                _replace(store,key,old,gap,response,adapter)
                return True
            except ValueError as exc:
                state,due,reason='unresolved',0,str(exc)[:500]
        with store._connection() as db:
            db.execute('UPDATE collection_repair_jobs SET state=?,due=?,reason=? WHERE study=? AND attempt=? AND job=?',
                       (state,due,reason,key,old,raw))
    return True
