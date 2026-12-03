"""Checkpoint-owned evidence for the opt-in complete-context review policy."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json

from . import review_metadata
from .evidence import text_hash
from .metadata_recovery import has_provider_retry


class StaleEvidence(RuntimeError):
    """Collection changed before a review could use or commit its evidence."""


def settings(store):
    if not hasattr(store, "get_meta"):
        return None
    value = store.get_meta("fibrosis_review_trial")
    return value if isinstance(value, dict) and value.get("version") == 1 else None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def final_only(store, key):
    if not settings(store) or not store.get_meta("review_repair/" + key):
        return False
    position = store.get_meta("pipeline_position") or {}
    return position.get("stage") != "review" or bool(position.get("early_review"))


def register(store, records, links):
    """Publish original membership and every publication identity in a single transaction."""
    from ThematicAtlases.filterer.filterer import AtlasFilterer
    publications = {}
    for row in records:
        for pub in row.get("publications", ()):
            ref = AtlasFilterer.publication_text_ref(pub)
            if ref:
                key = f"{pub.get('source', '')}:{pub.get('epmc_id', '')}"
                publications[ref, key] = str(pub.get("pmid") or "")
    if store.get_meta("active_discovery_configuration"):
        from .views import CheckpointViews
        linked = {ref for ref, _ in publications}
        for pub in CheckpointViews(store).publications():
            ref = AtlasFilterer.publication_text_ref(pub)
            if ref in linked:
                key = f"{pub.get('source', '')}:{pub.get('epmc_id', '')}"
                publications[ref, key] = str(pub.get("pmid") or "")
    with store._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS review_paper_routes(
            ref TEXT, key TEXT, pmid TEXT, revision INTEGER, PRIMARY KEY(ref,key))""")
        db.execute("""CREATE TABLE IF NOT EXISTS review_discovery_changes(
            stage TEXT, key TEXT, revision INTEGER, PRIMARY KEY(stage,key))""")
        for event, row in (("INSERT","NEW"), ("UPDATE","NEW"), ("DELETE","OLD")):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS review_discovery_{event} AFTER {event}
                ON checkpoint_items WHEN {row}.stage IN ('publication_text','datalinks','pubmed_gds_links','gds_summaries','geo_resolution','species_screen','metadata_conversion')
                BEGIN INSERT INTO review_discovery_changes VALUES({row}.stage,{row}.item_key,
                (SELECT coalesce(max(revision),0)+1 FROM review_discovery_changes))
                ON CONFLICT(stage,key) DO UPDATE SET revision=excluded.revision; END""")
        db.execute("CREATE INDEX IF NOT EXISTS review_discovery_revision ON review_discovery_changes(revision)")
        revision = db.execute("SELECT coalesce(max(revision),0) FROM review_discovery_changes").fetchone()[0]
        db.execute("CREATE TABLE IF NOT EXISTS review_admission(ref TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        db.execute("DELETE FROM review_paper_routes")
        db.executemany("INSERT INTO review_paper_routes VALUES(?,?,?,?)",
                       ((ref, key, pmid, revision) for (ref,key),pmid in publications.items()))
        db.execute("DELETE FROM review_study_links")
        db.executemany("INSERT INTO review_study_links VALUES(?,?)",
                       ((ref,key) for ref,keys in links.items() for key in keys))


def source_sections(pub):
    for name in ("text", "title", "abstractText", "abstract"):
        value = pub.get(name)
        if isinstance(value, str) and value.strip():
            yield name, value
    for index, link in enumerate(pub.get("full_text_links") or ()):
        if isinstance(link, str) and link:
            yield f"full_text_links/{index}", link


def collected_article(proof):
    """Join distinct collected text while retaining each section's original route and digest."""
    parts, locations = [], []
    for route, name, sha in proof.inputs["publication_sections"]:
        if not locations or locations[-1]["route"] != route:
            saved = proof.store.get("publication_text", route)
            fields = dict(source_sections(((saved or {}).get("payload") or {}).get("publication") or {}))
        value = fields.get(name)
        if value is None or text_hash(value) != sha:
            raise StaleEvidence("Collected publication section changed")
        location = next(((i, part.index(value)) for i,part in enumerate(parts) if value in part), None)
        if location is None:
            location = len(parts), 0
            parts.append(value)
        locations.append({"route":route,"field":name,"sha256":sha,"part":location[0],"offset":location[1]})
    return "\n\n".join(parts), locations


def current_decisions(store, texts, contexts, *, include_sections=False):
    """Only pass a decision to the final filter while its evidence still matches."""
    current = {}
    for ref, paper in texts.items():
        context = contexts[ref]
        proof = inspect_paper(store, ref, context.get("collected_study_attempts", {}))
        if proof.ready and proof.identity == context.get("collected_evidence_sha256") and paper.get("agentic_curator"):
            if include_sections:
                try:
                    text, locations = collected_article(proof)
                    proof.check()
                except StaleEvidence:
                    continue
                paper = {**paper, "text":text, "review_text_sections":locations}
            if 'collection_evidence' in proof.inputs:
                paper = {**paper, 'agentic_curator': {**paper['agentic_curator'],
                        'collection_evidence':proof.inputs['collection_evidence']}}
            current[ref] = paper
    return current


def record_admission(store, reasons):
    with store._connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS review_admission(ref TEXT PRIMARY KEY, reason TEXT NOT NULL)")
        db.executemany("""INSERT INTO review_admission VALUES(?,?) ON CONFLICT(ref) DO UPDATE
            SET reason=excluded.reason WHERE reason!=excluded.reason""",reasons)


def settled_text(item):
    if not item:
        return False
    payload = item.get("payload") or {}
    from ThematicAtlases.integrations.europe_pmc import PUBLICATION_TEXT_CONTRACT_VERSION
    from ThematicAtlases.integrations.pmc_text import publication_pmcid
    if payload.get("contract_version") != PUBLICATION_TEXT_CONTRACT_VERSION:
        return False
    pub = payload.get("publication") or {}
    text = pub.get("text")
    if not (isinstance(text, str) and text.strip() and payload.get("extraction_complete")
            and payload.get("extraction_enabled") and isinstance(payload.get("records"), list)
            and payload.get("text_sha256", text_hash(text)) == text_hash(text)):
        return False
    if payload.get("next_retry_at") is not None:
        return False
    if "text_sha256" not in payload:
        from ThematicAtlases.integrations.europe_pmc import EuropePMCWrapper
        extracted = EuropePMCWrapper().accessions_from_fulltexts([pub])
        def identities(records):
            return [(record.get("datalink_id"), record.get("datalink_id_scheme")) for record in records]
        if identities(extracted) != identities(payload["records"]):
            return False
    full = pub.get("full_text_status")
    if full == "unavailable" and publication_pmcid(pub):
        attempts = payload.get("pmc_text_attempts") or {}
        if not payload.get("pmc_text_policy") or any(
            attempts.get(route, {}).get("status") != "terminal_error" or attempts[route].get("http_status") != 404
            for route in ("fullTextXML", "ncbiBioC")
        ):
            return False
    if item["status"] == "available":
        return full == "available" or (pub.get("text_source") == "abstractText"
               and full in {"not_open_access", "missing_pmcid", "unavailable"})
    if item["status"] == "terminal_error" and full == "unavailable" and pub.get("text_source") == "abstractText":
        try:
            error = json.loads(item.get("error") or "{}")
        except (TypeError, ValueError):
            return False
        return isinstance(error,dict) and error.get("http_status") == 404
    return False


def _cached_rows(store, publications, items):
    from ThematicAtlases.runtime.views import CheckpointViews
    from ThematicAtlases.bootstrap import AtlasRuntimeFactory
    repositories = store.get_meta("review_crossref_repositories")
    class PaperView:
        get_meta = store.get_meta
        get = store.get
        def items(self, stage):
            return items.get(stage, ())
        discovery_items = items
    collector = AtlasRuntimeFactory(metadata_repositories=repositories).build_collector()
    rows = CheckpointViews(PaperView()).discovery(publications=publications)
    return collector.filter_accessions(rows, metadata_repositories=repositories), collector


@dataclass
class PaperEvidence:
    store: object
    ref: str
    reason: str = ""
    inputs: dict = field(default_factory=dict)
    text: dict = field(default_factory=dict)
    rows: list | None = None
    context_studies: tuple = ()

    @property
    def ready(self):
        return not self.reason and bool(self.inputs)

    @property
    def identity(self):
        return digest(self.inputs) if self.ready else None

    def check(self):
        current = inspect_paper(self.store, self.ref, self.context_studies)
        if not self.ready or current.identity != self.identity:
            raise StaleEvidence(current.reason or "Changed paper evidence")

    @contextmanager
    def transaction(self):
        # WAL data_version detects a concurrent writer between the proof and writer lock.
        with self.store._connection() as db:
            while True:
                before = db.execute("PRAGMA data_version").fetchone()[0]
                self.check()
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA data_version").fetchone()[0] == before:
                    break
                db.rollback()
            yield db

    def save(self, key, ordinal, status, payload, **errors):
        with self.transaction() as db:
            self.store._put_row(db, "thematic_review", key, ordinal, status, self.store._json(payload),
                                errors.get("error"), errors.get("error_type"), errors.get("failure_category"))


def inspect_paper(store, ref, context_studies=()):
    paper = PaperEvidence(store, ref, context_studies=tuple(sorted(context_studies)))
    def block(reason):
        paper.reason = reason
        return paper
    with store._connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='review_paper_routes'").fetchone():
            return block("publication membership not collected")
        routes = list(db.execute("SELECT key,pmid,revision FROM review_paper_routes WHERE ref=? ORDER BY key", (ref,)))
    if not routes:
        return block("publication membership not collected")
    texts, pubs, witnesses, dependencies = [], [], [], []
    items = {"publication_text": [], "datalinks": []}
    for key, pmid, revision in routes:
        item = store.get("publication_text", key)
        if not settled_text(item):
            return block("text or accession extraction unsettled: " + key)
        payload = item["payload"]
        pub = payload["publication"]
        pubs.append(pub)
        items["publication_text"].append(item)
        chosen = {k:pub[k] for k in ("text", "text_source", "full_text_status")}
        texts.append((chosen["full_text_status"] != "available", key, chosen))
        links = store.get("datalinks", key)
        if not links or links["status"] not in {"available","no_data"}:
            return block("publication links unsettled: " + key)
        items["datalinks"].append(links)
        routes_seen = [("publication_text", key), ("datalinks", key)]
        graph = {}
        if pmid:
            linked = store.get("pubmed_gds_links", pmid)
            if not linked or linked["status"] not in {"available","no_data"}:
                return block("GEO graph unsettled: " + pmid)
            routes_seen.append(("pubmed_gds_links", pmid))
            for uid in (linked.get("payload") or {}).get("target_uids", []):
                uid = str(uid)
                summary = store.get("gds_summaries", uid)
                if not summary or summary["status"] not in {"available","no_data"}:
                    return block("GEO summary unsettled: " + uid)
                graph[uid] = summary["payload"]
                routes_seen.append(("gds_summaries", uid))
        witnesses.append([key, text_hash(pub["text"]), pub["full_text_status"], pub["text_source"],
                          digest(payload["records"]), digest(links["payload"]), digest(graph),
                          digest([payload["contract_version"], payload.get("pmc_text_policy"), payload.get("pmc_text_attempts")])])
        dependencies.extend((stage, k, revision) for stage,k in routes_seen)
    with store._connection() as db:
        changed = any(db.execute("SELECT 1 FROM review_discovery_changes WHERE stage=? AND key=? AND revision>?",
                                 dependency).fetchone() for dependency in dependencies)
    raw = store.review_study_links([ref]).get(ref, set())
    if changed:
        paper.rows, collector = _cached_rows(store, pubs, items)
        raw = review_metadata.study_links(paper.rows, collector, store.get_meta("review_crossref_repositories")).get(ref,set())
    raw = {k for k in raw if review_metadata.is_study_link(k)}
    resolved = review_metadata.resolve_studies(store, raw)
    roots = {root for key in raw for root in resolved.get(key, {key})}
    excluded = review_metadata.exclusions(store, roots)
    active = roots - excluded
    if not active:
        return block("no linked in-scope study")
    active.update(context_studies)
    attempts = review_metadata.complete_attempts(store, active)
    if active != attempts.keys():
        return block("incomplete or unresolved study: " + ", ".join(sorted(active-attempts.keys())))
    collection = {}
    strict = store.get_meta('collection_evidence_policy')
    for study in active:
        item = store.get("metadata_conversion", study, summary=True)
        if not item or (item.get("storage_attempt") or item.get("legacy_version")) != attempts[study]:
            return block("study attempt changed: " + study)
        if strict:
            evidence = item.get('collection_evidence') or {}
            if evidence.get('state') != 'complete' or evidence.get('attempt') != attempts[study]:
                return block("incomplete collection: " + study)
            collection[study] = evidence
        with store._connection() as db:
            if item.get("storage_attempt"):
                from .conversion_blocks import read_json
                outcome = read_json(db,item["storage_attempt"],"layout")["body"]["outcome"]
                valid = (outcome.get("execution"),outcome.get("validation"))
            else:
                valid = tuple(db.execute("""SELECT json_extract(payload,'$.outcome.execution'),
                    json_extract(payload,'$.outcome.validation') FROM checkpoint_items
                    WHERE stage='metadata_conversion' AND item_key=?""",(study,)).fetchone())
        if valid != ("succeeded","valid"):
            return block("study validation unsettled: " + study)
        if has_provider_retry(item):
            return block("pending study enrichment: " + study)
    with store._connection() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='ena_file_requests'").fetchone():
            for study in active:
                if db.execute("SELECT 1 FROM ena_file_requests WHERE origin=? AND state IN ('pending','received') LIMIT 1",
                              (attempts[study],)).fetchone():
                    return block("pending ENA enrichment: " + study)
    _, key, text = min(texts, key=lambda row:row[:2])
    paper.text = {**text, "checkpoint_key":key}
    by_key = {route[0]: pub for route,pub in zip(routes,pubs)}
    section_order = [key, *(route for route in by_key if route != key)]
    sections = [[route, name, text_hash(value)] for route in section_order for name,value in source_sections(by_key[route])]
    from agentic_curator.curators.thematic_reviewer.full_evidence import VERSION
    paper.inputs = {"version": 1, "coverage":VERSION, "text_routes":witnesses,
                    "publication_sections":sections,
                    "original_links":sorted(raw), "resolved":{k:sorted(v) for k,v in sorted(resolved.items())},
                    "excluded":sorted(excluded), "attempts":attempts, "selected_text":key}
    if strict:
        paper.inputs["collection_evidence"] = collection
    return paper
