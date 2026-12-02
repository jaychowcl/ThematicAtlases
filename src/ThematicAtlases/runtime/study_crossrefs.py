"""Resolve unsupported study accessions only from the provider's series-level identity fields."""
from collections import defaultdict
from contextlib import closing
import re

from .conversion_records import projected_payload
from .review_metadata import required

# Only study identifiers qualify. A related BioProject, citation or sample link is insufficient.
DATABASES = {
    "bioproject": ("bioproject", r"PRJ(?:NA|DB|EB|DA)\d+"),
    "sra": ("insdc", r"[SED]RP\d+"), "ena": ("insdc", r"[SED]RP\d+"),
    "ddbj": ("insdc", r"[SED]RP\d+"), "insdc": ("insdc", r"[SED]RP\d+"),
    "ega": ("ega", r"EGA[DS]\d+"), "dbgap": ("dbgap", r"PHS\d+"),
    "ngdc": ("ngdc", r"CRA\d+"), "biostudies": ("biostudies", r"S-[A-Z0-9-]+"),
    "pride": ("pride", r"PXD\d+"), "geo": ("geo", r"GSE\d+"),
    "arrayexpress": ("arrayexpress", r"E-[A-Z]+-\d+"),
}


def declared(study, headers):
    aliases=set()
    own=study.split(':',1)[1]
    for header in headers or ():
        series=header.get('series') or {}
        if str(series.get('iid','')).upper()!=own.upper():
            continue
        for ref in series.get('accession') or ():
            if not isinstance(ref,dict):
                continue
            name=str(ref.get('database','')).strip().lower()
            value=str(ref.get('value','')).strip().upper()
            kind=DATABASES.get(name)
            if kind and re.fullmatch(kind[1],value) and value!=own:
                aliases.add(f'{kind[0]}:{value}')
    return sorted(aliases)


def _generation(store):
    with store._connection() as db:
        if not hasattr(store, '_study_crossref_generation_ready'):
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS study_identity_generation(id INTEGER PRIMARY KEY, value INTEGER NOT NULL)')
            db.execute('INSERT OR IGNORE INTO study_identity_generation VALUES(1,0)')
            for event, row in (('INSERT','NEW'),('UPDATE','NEW'),('DELETE','OLD')):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_study_identity_{event} AFTER {event}
                    ON checkpoint_items WHEN {row}.stage='metadata_conversion' BEGIN
                    UPDATE study_identity_generation SET value=value+1 WHERE id=1; END""")
            db.commit()
            store._study_crossref_generation_ready=True
        return db.execute('SELECT value FROM study_identity_generation WHERE id=1').fetchone()[0]


def _study_headers(store, item):
    """Read only series identity from validated block attempts which predate headers."""
    from . import conversion_blocks as blocks
    from .conversion_records import MINIML_CHECKPOINT_PAYLOAD_VERSION, MINIML_SCHEMA_VERSION
    attempt = item.get("storage_attempt")
    if attempt:
        with store._connection() as db:
            layout = blocks.read_json(db, attempt, "layout")
            body = layout["body"]
            if (body.get("miniml_checkpoint_payload_version") == MINIML_CHECKPOINT_PAYLOAD_VERSION
                    and body.get("miniml_schema_version") == MINIML_SCHEMA_VERSION):
                if layout.get("package_headers") is not None:
                    return layout["package_headers"]
                outcome = body.get("outcome") or {}
                if outcome.get("execution") == "succeeded" and outcome.get("validation") == "valid":
                    import ijson
                    headers = []
                    for index in range(layout["packages"]):
                        series = ijson.sendable_list()
                        with closing(ijson.items_coro(series, "series")) as parser:
                            for block in blocks.read_blocks(db, attempt, f"package/{index}"):
                                parser.send(block)
                        if len(series) == 1 and isinstance(series[0], dict):
                            headers.append({"series": {k: series[0][k] for k in ("iid", "accession") if k in series[0]}})
                    return headers
    return projected_payload(store, item)[2]


def verified(store, sources, repositories):
    if not required(store) or not sources or not hasattr(store,'_connection'):
        return {}
    scope = tuple(sorted(repositories))
    generation = _generation(store)
    cached = getattr(store,'_study_crossref_index',None)
    if cached is None or cached[:2] != (generation,scope):
        hits = defaultdict(list)
        previous = getattr(store, "_study_identity_attempts", {})
        attempts = {}
        for item in store.items('metadata_conversion',summary=True):
            if item.get('status')!='available' or not item.get('package_count') or item['key'].split(':',1)[0] not in scope:
                continue
            identity = (item['key'], item.get('storage_attempt') or item['legacy_version'])
            aliases = previous.get(identity)
            if aliases is None:
                aliases = declared(item['key'], _study_headers(store, item))
            attempts[identity] = aliases
            for key in aliases:
                hits[key].append(item['key'])
        store._study_identity_attempts = attempts
        if generation != _generation(store):
            return {}
        cached = generation,scope,{key:v[0] for key,v in hits.items() if len(v)==1}
        store._study_crossref_index=cached
    return {key:cached[2][key] for key in sources if key in cached[2]}


def project_records(records, store, repositories):
    if not required(store):
        return records
    if not isinstance(records,(list,tuple)):
        records=list(records)
    unsupported={f"{r['metadata_repository']}:{r['datalink_id'].upper()}" for r in records
                 if r.get('metadata_status')=='unsupported' and r.get('metadata_repository')}
    if not unsupported:
        return records
    mapping=verified(store,unsupported,repositories)
    result=[]
    for record in records:
        key=f"{record.get('metadata_repository')}:{record['datalink_id'].upper()}"
        target=mapping.get(key) if record.get('metadata_status')=='unsupported' else None
        if target:
            repository,accession=target.split(':',1)
            origin={'repository':record['metadata_repository'],'accession':record['datalink_id'],
                    'source':'provider series.accession','study':target}
            result.append({**record,'metadata_repository':repository,'accession_repository':repository,
                           'datalink_id':accession,'metadata_status':'pending',
                           'original_datalinks':[*record.get('original_datalinks',()),origin]})
        elif record.get('metadata_status')=='unsupported':
            result.append({**record,'unresolved_study_reason':'No unique provider-declared study accession in a configured repository'})
        else:
            result.append(record)
    return result
