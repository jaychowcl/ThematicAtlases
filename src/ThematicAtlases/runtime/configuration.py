"""Canonical workflow identity shared by create, resume, amendments and forks."""
from copy import deepcopy

DEFAULTS = {
    'query': [], 'query_file': None, 'theme': None, 'review_filter': 'none',
    'review_strategy': 'direct', 'max_review_criteria': 12, 'prune_accessions': False,
    'metadata_repositories': None, 'max_publications': None,
    'max_publications_per_query': None, 'collect_metadata': True,
    'review_before_metadata': False, 'scrape_fulltext_accessions': True,
    'thematic_review': True,
}


def workflow_configuration(configuration, *, manifest=None):
    """Normalize omitted defaults using the saved manifest for legacy traces.

    Unknown identity members are retained so incompatible upstream contracts
    cannot disappear during comparison. Query text and ordering are preserved.
    """
    manifest = manifest or {}
    defaults = {key: manifest.get(key, value) for key, value in DEFAULTS.items()}
    result = {**deepcopy(defaults), **deepcopy(configuration)}
    result['query'] = list(result.get('query') or [])
    caps = result.get('max_publications_per_query')
    if caps is not None and all(cap is None for cap in caps):
        result['max_publications_per_query'] = None
    return result


def discovery_configuration(queries, max_publications=None, max_publications_per_query=None, *, scrape_fulltext_accessions=True):
    return {'queries': list(queries), 'max_publications': max_publications,
            'max_publications_per_query': list(max_publications_per_query) if max_publications_per_query is not None else None,
            'scrape_fulltext_accessions': scrape_fulltext_accessions}
