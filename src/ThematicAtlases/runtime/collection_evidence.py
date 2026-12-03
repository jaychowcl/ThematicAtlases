"""Versioned, attempt-bound collection facts for strict review and reporting."""
from contextlib import closing
import hashlib
import json

from meta_standards_converter.metadata.collection_evidence import VERSION, assess
from . import conversion_blocks as blocks

POLICY_KEY = "collection_evidence_policy"


def enabled(db):
    row = db.execute("SELECT value FROM checkpoint_meta WHERE key=?", (POLICY_KEY,)).fetchone()
    return row is not None and json.loads(row[0]) == VERSION


def tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS study_collection_evidence(
        study TEXT PRIMARY KEY, attempt TEXT NOT NULL, version INTEGER NOT NULL,
        state TEXT NOT NULL, digest TEXT NOT NULL, facts TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS collection_package_sources(
        dataset TEXT, study TEXT, attempt TEXT, idx INTEGER, PRIMARY KEY(dataset,study,idx))""")
    db.execute("""CREATE TABLE IF NOT EXISTS collection_citation_sources(
        pmid TEXT, study TEXT, attempt TEXT, path TEXT, citation TEXT, digest TEXT,
        PRIMARY KEY(pmid,study,path))""")
    db.execute("""CREATE TABLE IF NOT EXISTS collection_repair_jobs(
        study TEXT, job TEXT, attempt TEXT, state TEXT, due REAL, reason TEXT, PRIMARY KEY(study,job))""")
    db.execute("CREATE INDEX IF NOT EXISTS collection_repair_due ON collection_repair_jobs(state,due)")
    db.execute("""CREATE TABLE IF NOT EXISTS collection_source_responses(
        query TEXT PRIMARY KEY, state TEXT, tries INTEGER, due REAL, receipt TEXT, reason TEXT)""")


def schema(db):
    tables(db)
    # Imports or direct replacement cannot reuse a previously computed positive.
    for event, row in (('UPDATE','NEW'), ('DELETE','OLD'), ('INSERT','NEW')):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS collection_evidence_{event}
            AFTER {event} ON checkpoint_items WHEN {row}.stage='metadata_conversion'
            BEGIN DELETE FROM study_collection_evidence WHERE study={row}.item_key; END""")


EFFECTIVE_STATE = """CASE WHEN e.state='repairable' AND EXISTS(SELECT 1 FROM collection_repair_jobs j
    WHERE j.study=e.study AND j.attempt=e.attempt AND j.state='unresolved') THEN 'unresolved' ELSE e.state END"""


def attach(db, item):
    if not item or not enabled(db):
        return item
    attempt = item.get('storage_attempt') or item.get('legacy_version') or ''
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='study_collection_evidence'").fetchone():
        item['collection_evidence'] = dict(version=VERSION,state='unassessed',digest=None)
        return item
    row = db.execute(f"SELECT {EFFECTIVE_STATE},digest FROM study_collection_evidence e WHERE study=? AND attempt=? AND version=?",
                     (item['key'], attempt, VERSION)).fetchone()
    item['collection_evidence'] = dict(version=VERSION, study=item['key'], attempt=attempt, state=row[0] if row else 'unassessed',
                                       digest=row[1] if row else None)
    return item


def record(db, key, attempt, facts):
    clean = dict(facts)
    sources = clean.pop('_sources', ())
    # Each canonical job includes its operation, exact owner, run roster and required fields.
    # Preserve dispositions only for the identical gap in a replacement attempt.
    prior = {job:(state,due,reason) for job,state,due,reason in db.execute(
        "SELECT job,state,due,reason FROM collection_repair_jobs WHERE study=? AND (state!='pending' OR due!=0 OR reason IS NOT NULL)",
        (key,))}
    for table in ('collection_citation_sources','collection_package_sources','collection_repair_jobs'):
        db.execute('DELETE FROM '+table+' WHERE study=?',(key,))
    for index, dataset, citations in sources:
        db.execute('INSERT INTO collection_package_sources VALUES(?,?,?,?)',(dataset,key,attempt,index))
        for j, citation in enumerate(citations):
            pmid = str(citation.get('pubmed_id') or '')
            if not pmid.isascii() or not pmid.isdecimal():
                continue
            raw = json.dumps(citation,sort_keys=True,separators=(',',':'))
            db.execute('INSERT INTO collection_citation_sources VALUES(?,?,?,?,?,?)',
                       (pmid,key,attempt,f'/packages/{index}/series/pubmed_publication/{j}',raw,hashlib.sha256(raw.encode()).hexdigest()))
    for gap in clean['gaps']:
        if gap.get('repairable') and gap['operation'] in ('run_lookup','publication_lookup'):
            job = json.dumps(gap,sort_keys=True,separators=(',',':'))
            state,due,reason = prior.get(job, ('pending',0,None))
            db.execute("INSERT OR IGNORE INTO collection_repair_jobs VALUES(?,?,?,?,?,?)",
                       (key,job,attempt,state,due,reason))
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(raw.encode()).hexdigest()
    db.execute("INSERT OR REPLACE INTO study_collection_evidence VALUES(?,?,?,?,?,?)",
               (key, attempt, VERSION, facts['state'], digest, raw))


def _items(db, attempt, stream, selector):
    import ijson
    items = ijson.sendable_list()
    with closing(ijson.items_coro(items, selector)) as parser:
        for raw in blocks.read_blocks(db, attempt, stream):
            parser.send(raw)
            yield from items
            del items[:]
    yield from items


def _packages(db, attempt, count, rowid):
    for index in range(count):
        if attempt:
            stream = f'package/{index}'
            with closing(_items(db, attempt, stream, 'series')) as source:
                series = next(source, {})
            samples = _items(db, attempt, stream, 'sample.item')
        else:
            path = f'$.packages[{index}]'
            row = db.execute("SELECT json_extract(payload,?) FROM checkpoint_items WHERE rowid=?",
                             (path+'.series', rowid)).fetchone()
            series = json.loads(row[0] or '{}')
            samples = (json.loads(v[0]) for v in db.execute("""SELECT j.value FROM checkpoint_items i,
                json_each(i.payload,?) j WHERE i.rowid=?""", (path+'.sample', rowid)))
        yield {'series': series, 'sample': samples}


def compute(db, key, *, provided=None):
    rowid, status, cached, marker = db.execute("""SELECT i.rowid,i.status,p.summary,
        CASE WHEN p.summary IS NULL THEN i.payload END FROM checkpoint_items i
        LEFT JOIN checkpoint_legacy_projection p ON i.item_key=p.item_key AND p.version=1
        WHERE i.stage='metadata_conversion' AND i.item_key=?""", (key,)).fetchone()
    payload = json.loads(marker or '{}')
    if blocks.is_marker(payload):
        attempt = identity = payload['attempt']
        count = payload['package_count']
        provider = payload['has_provider_retry']
    else:
        view = json.loads(cached or '{}')
        attempt = None
        identity = view.get('legacy_version') or payload.get('attempt_id')
        if not identity:
            identity = hashlib.sha256((marker or 'null').encode()).hexdigest()
        count = view.get('package_count',len(payload.get('packages') or ()))
        provider = view.get('has_provider_retry',False)
    if status != 'available':
        return identity, {'version':VERSION, 'state':'unresolved','gaps':[
            {'operation':'conversion','reason':status,'repairable':False}]}
    sources = []
    def evaluate(packages, outcome):
        def indexed():
            for index, package in enumerate(packages):
                series = package.get('series') or {}
                sources.append((index,str(series.get('iid') or ''),series.get('pubmed_publication') or []))
                yield package
        result = assess(indexed(), outcome, provider_pending=provider)
        return identity, {**result, '_sources':sources}
    if provided is not None:
        packages, outcome = provided
        if not isinstance(outcome, dict):
            outcome = {name:getattr(outcome,name,None) for name in ('execution','validation','completeness','preparation')}
        return evaluate(packages, outcome)
    if attempt:
        outcome = blocks.read_json(db,attempt,'layout')['body'].get('outcome') or {}
    else:
        axes = ('execution','validation','completeness','preparation')
        expressions = ','.join(f"json_extract(payload,'$.outcome.{k}')" for k in axes)
        values = db.execute('SELECT '+expressions+' FROM checkpoint_items WHERE rowid=?',(rowid,)).fetchone()
        outcome = dict(zip(axes, values))
        if outcome['preparation'] is not None:
            outcome['preparation'] = json.loads(outcome['preparation'])
        else:
            del outcome['preparation']
    return evaluate(_packages(db,attempt,count,rowid), outcome)


def backfill(db):
    schema(db)
    rows = db.execute("""SELECT item_key FROM checkpoint_items WHERE stage='metadata_conversion'
        AND item_key NOT IN (SELECT study FROM study_collection_evidence WHERE version=?) ORDER BY ordinal""",(VERSION,)).fetchall()
    for (key,) in rows:
        attempt, result = compute(db,key)
        record(db,key,attempt,result)
    return len(rows)


def counts(db):
    if not enabled(db):
        return {}
    totals = dict(db.execute(f"SELECT {EFFECTIVE_STATE},count(*) FROM study_collection_evidence e WHERE version=? GROUP BY 1",(VERSION,)))
    all_studies = db.execute("SELECT count(*) FROM checkpoint_items WHERE stage='metadata_conversion'").fetchone()[0]
    if all_studies != sum(totals.values()):
        totals['unassessed'] = all_studies - sum(totals.values())
    return totals
