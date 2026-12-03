"""Prime exact provider responses for the due repairs; commits remain study-owned."""
import json
import os
import time

from meta_standards_converter.sources.enrichment_batch import ExperimentBatch, enabled
from meta_standards_converter.sources.insdc import INSDCWebfetcher
from meta_standards_converter.sources.pubmed import PubmedWebFetcher


def _article_ids(store, study, requested):
    from .collection_repairs import _local
    with store._connection() as db:
        rows = db.execute("""SELECT j.study,j.job FROM collection_repair_jobs j
            JOIN study_collection_evidence e ON e.study=j.study AND e.attempt=j.attempt
            LEFT JOIN checkpoint_items s ON s.stage='species_screen' AND s.item_key=j.study
            LEFT JOIN collection_source_responses r ON r.query=json_array('article',json_extract(j.job,'$.identifier'),json('[]'))
            WHERE j.state='pending' AND j.due<=? AND json_extract(j.job,'$.operation')='publication_lookup'
            AND coalesce(json_extract(s.payload,'$.disposition'),'')!='excluded'
            AND (r.query IS NULL OR (r.state='pending' AND r.due<=?))
            ORDER BY j.due,j.rowid LIMIT 256""",(time.time(),time.time())).fetchall()
    ids = [requested]
    for key, raw in rows:
        gap=json.loads(raw)
        if gap['identifier'] not in ids and not _local(store,key,gap):
            ids.append(gap['identifier'])
        if len(ids)==50:
            break
    return ids


def _owned_files(store, study, attempt, gaps, profile):
    from . import collection_evidence, conversion_blocks
    from .collection_repairs import _operation, _sample, _digest
    by_sample = {}
    for gap in gaps:
        if _operation(gap)=='files':
            by_sample.setdefault(gap['sample'],[]).append(gap)
    result = {}
    with store._connection() as db:
        db.execute('BEGIN')
        matches = db.execute("""SELECT p.idx,i.rowid,json_extract(i.payload,'$._storage')
            FROM collection_package_sources p JOIN checkpoint_items i ON i.stage='metadata_conversion' AND i.item_key=p.study
            WHERE p.study=? AND p.attempt=? AND p.dataset=?""",(study,attempt,gaps[0]['dataset'])).fetchall()
        if len(matches)!=1:
            return result
        idx,rowid,fmt = matches[0]
        if fmt==conversion_blocks.FORMAT:
            samples = collection_evidence._items(db,attempt,'package/'+str(idx),'sample.item')
        else:
            samples = (json.loads(r[0]) for r in db.execute("""SELECT j.value FROM checkpoint_items i,
                json_each(i.payload,?) j WHERE i.rowid=?""",(f'$.packages[{idx}].sample',rowid)))
        owners = {}
        for sample in samples:
            for gap in by_sample.get(sample.get('iid'),()):
                ident = gap['identifier']
                key = (gap['sample'],ident)
                if key in owners or not _sample({'sample':[sample]},gap['sample'],ident):
                    owners[key] = None
                    continue
                rows = [r for r in sample.get('sra_run',[]) if r.get('experiment')==ident and r.get('run') in gap['runs']]
                projects = {r.get('study') for r in rows}
                owner_ids = {tuple(filter(None,(r.get('sample'),r.get('biosample')))) for r in rows}
                if (len(projects)==len(owner_ids)==1 and len(rows)==len(set(gap['runs']))
                        and {r.get('run') for r in rows}==set(gap['runs'])):
                    owners[key] = (projects.pop(),set(owner_ids.pop()),gap['runs'])
                else:
                    owners[key] = None
    # A download can take minutes. Release the SQLite read snapshot before contacting ENA.
    with ExperimentBatch(INSDCWebfetcher(resource_profile=profile),[]) as batch:
        for (sample,ident),owner in owners.items():
            if owner:
                project, ids, runs = owner
                files = batch.owned_files(project,ident,ids,runs)
                if files:
                    result[sample,ident] = dict(provider='ena',identifier=ident,files=files,
                        paths=batch.file_proof,source_sha256=_digest(batch.file_proof))
    return result


def batched_fetch(store, key, attempt, gaps, adapter, converter):
    from .collection_repairs import _fetch, _operation
    articles = files = None

    def fetch(gap):
        nonlocal articles, files
        if enabled():
            op, ident = _operation(gap), gap['identifier']
            if op=='article' and articles is None and os.environ.get('MSC_COLLECTION_CACHE'):
                # Multiple study workers can want the same articles. The second checks the shared cache.
                service = PubmedWebFetcher(resource_profile=adapter.profile)
                with store.item_lock('collection_prefetch','pubmed'):
                    articles = service.article_fields_many(_article_ids(store,key,ident))
            if op=='article' and articles and ident in articles:
                return articles[ident]
            if op=='files' and files is None:
                files = _owned_files(store,key,attempt,gaps,adapter.profile)
            if op=='files' and files and (gap['sample'],ident) in files:
                return files[gap['sample'],ident]
        return _fetch(adapter,converter,gap)
    return fetch
