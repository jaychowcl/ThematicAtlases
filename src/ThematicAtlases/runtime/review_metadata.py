"""Per-paper study requirements for traces that require complete collected metadata."""
from collections import defaultdict
import re

from .conversion_records import SOURCE
from .conversion_scope import is_exclusion, policy_taxon

POLICY = "all_linked_complete"


def required(store):
    return callable(getattr(store, "get_meta", None)) and store.get_meta("review_metadata_policy") == POLICY


def is_study_link(key):
    """GEO platforms describe instruments and remain in discovery provenance."""
    return re.fullmatch(r"geo:GPL[0-9]+", key, re.I) is None


def study_links(records, collector, repositories):
    from ThematicAtlases.filterer.filterer import AtlasFilterer

    links = defaultdict(set)
    for row in records:
        repository = collector.metadata_repository(row, repositories) or collector.unsupported_metadata_repository(row)
        if repository:
            key = f"{repository}:{row['datalink_id'].upper()}"
            if not is_study_link(key):
                continue
            for publication in row.get("publications", ()):
                ref = AtlasFilterer.publication_text_ref(publication)
                if ref:
                    links[ref].add(key)
    return links


def record_links(store, records, collector, repositories):
    """Replace membership atomically after discovery, before resolution or family merging."""
    if required(store):
        store.set_meta('review_crossref_repositories',list(repositories))
        from . import settled_review
        links = study_links(records, collector, repositories)
        if settled_review.settings(store):
            settled_review.register(store, records, links)
        else:
            store.replace_review_study_links(links)


def resolve_studies(store, keys):
    indirect = {key for key in keys if key.startswith(("geo:GSM", "geo:GDS"))}
    mappings = store.item_states("geo_resolution", [key.split(":", 1)[1] for key in indirect])
    resolved = {}
    for key in indirect:
        row = mappings.get(key.split(":", 1)[1], {})
        roots = row.get("gse_accessions") or []
        if row.get("status") == "available" and roots and all(re.fullmatch(r"GSE[0-9]+", acc) for acc in roots):
            resolved[key] = {f"geo:{acc}" for acc in roots}
    if hasattr(store, 'get_meta'):
        scope=store.get_meta('review_crossref_repositories') or ()
        foreign={key for key in keys if key.split(':',1)[0] not in scope}
        if foreign and scope:
            from .study_crossrefs import verified
            resolved.update({key:{target} for key,target in verified(store,foreign,scope).items()})
    return resolved


def exclusions(store, keys):
    taxon = policy_taxon(store)
    if not taxon:
        return set()
    return {key for key, row in store.item_states("species_screen", keys).items() if is_exclusion(row, taxon)}


def complete_attempts(store, keys):
    attempts = {}
    for key, state in store.item_states("metadata_conversion", keys).items():
        if state["status"] != "available":
            continue
        item = store.get("metadata_conversion", key, summary=True)
        if (item and item["status"] == "available" and item.get("package_count")
                and item["payload"]["outcome"].get("completeness") == "complete"
                and (not store.get_meta("collection_evidence_policy") or
                     (item.get("collection_evidence") or {}).get("state") == "complete")):
            attempts[key] = item.get("storage_attempt") or item["legacy_version"]
    return attempts


def eligible_proofs(store, refs):
    """Return exact current attempts for each paper with at least one in-scope study."""
    links = store.review_study_links(refs)
    keys = {key for sources in links.values() for key in sources}
    resolved = resolve_studies(store, keys)
    active = {ref: {root for key in sources if is_study_link(key)
                    for root in resolved.get(key, {key})} for ref, sources in links.items()}
    excluded = exclusions(store, {key for roots in active.values() for key in roots})
    active = {ref: roots - excluded for ref, roots in active.items()}
    attempts = complete_attempts(store, {key for roots in active.values() for key in roots})
    return {ref: {key: attempts[key] for key in sorted(roots)} for ref, roots in active.items()
            if roots and roots <= attempts.keys()}


def projected_attempt(record):
    """Identify the package actually used to build the model context."""
    if record.get("metadata_status") != "available":
        return None
    source = record.get(SOURCE)
    if source is not None and source.index is not None:
        return source.key, source.attempt or source.legacy_version
    receipt = record.get("metadata_conversion")
    if getattr(receipt, "index", None) is not None and record.get("accession_metadata"):
        return receipt.key, receipt.attempt or receipt.get("attempt_id")
    return None


def with_link_identity(store,contexts):
    links=store.review_study_links(contexts)
    return {ref:{**context,'source_study_links':sorted(links.get(ref,()))} for ref,context in contexts.items()}


def select_publications(records, refs):
    from ThematicAtlases.filterer.filterer import AtlasFilterer

    for record in records:
        publications = [p for p in record.get("publications", ()) if AtlasFilterer.publication_text_ref(p) in refs]
        if publications:
            yield {**record, "publications": publications}


def matches(store, context, proof):
    observed = context.get("collected_study_attempts") or {}
    if not proof or context.get("incomplete_metadata") or not proof.keys() <= observed.keys():
        return False
    # A merged accession can acquire an additional source through another paper.
    extra = observed.keys() - proof.keys()
    expected = {**proof, **complete_attempts(store, extra)} if extra else proof
    return observed == expected
