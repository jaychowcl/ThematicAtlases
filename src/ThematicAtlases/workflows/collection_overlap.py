"""Schedule checkpoint-backed study work and thematic review alongside collection."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
import heapq
import logging
import os
from threading import Condition, Event

from ThematicAtlases.runtime.runner import runner_mode
from ThematicAtlases.runtime import review_metadata
from ThematicAtlases.runtime.conversion_records import reference_scope
from ThematicAtlases.runtime.conversion_scope import excluded_keys

logger = logging.getLogger(__name__)
_current = ContextVar("atlas_collection_overlap", default=None)


def review_phase(position, *, strict=False):
    return (not strict and position.get("phase") == "datalinks") or (
        position.get("early_review") is True and position.get("stage") == "metadata"
        and position.get("state") == "running"
    )


def current(store):
    session = _current.get()
    return session if session is not None and session.store is store else None


class PublicationFrontier:
    """A paper becomes a candidate when every linked source study is settled."""
    def __init__(self, records, collector, repositories, store):
        from ThematicAtlases.filterer.filterer import AtlasFilterer
        from .worker import TraceStageWorker
        self.records = records
        self.strict = review_metadata.required(store)
        self.identity = AtlasFilterer.publication_text_ref if self.strict else AtlasFilterer.publication_key
        self.by_publication = defaultdict(list)
        self.by_study = defaultdict(set)
        self.studies = defaultdict(set)
        pubs = {}
        indirect = store.item_states("geo_resolution", [
            r["datalink_id"].upper() for r in records if r["datalink_id"].upper().startswith(("GSM", "GDS"))
        ])
        for index, row in enumerate(records):
            repo = collector.metadata_repository(row, repositories)
            if not repo and self.strict:
                repo = collector.unsupported_metadata_repository(row)
            if not repo:
                continue
            accession = str(row["datalink_id"]).upper()
            if self.strict and not review_metadata.is_study_link(f"{repo}:{accession}"):
                continue
            if not self.strict and repo == "geo" and not accession.startswith("GSE"):
                mapping = indirect.get(accession, {})
                if not self.strict and mapping.get("status") == "no_data":
                    continue
                if mapping.get("status") == "available":
                    accession = mapping.get("gse_accession") or accession
            key = f"{repo}:{accession}"
            for pub in row.get("publications", ()):
                identity = self.identity(pub)
                pubs[AtlasFilterer.publication_key(pub)] = pub
                self.by_publication[identity].append(index)
                self.by_study[key].add(identity)
                self.studies[identity].add(key)
        text_key = TraceStageWorker.publication_checkpoint_key
        refs = [text_key(p) for p in pubs.values()]
        links = store.item_states("datalinks", refs)
        texts = store.item_states("publication_text", refs)
        graphs = store.item_states("pubmed_gds_links", [str(p["pmid"]) for p in pubs.values() if p.get("pmid")])
        summaries = store.item_states("gds_summaries", [str(uid) for g in graphs.values() for uid in g["target_uids"]])
        self.eligible = set(self.studies)
        for pub in pubs.values():
            identity = self.identity(pub)
            ref = text_key(pub)
            text = texts.get(ref, {})
            if links.get(ref, {}).get("status") not in TraceStageWorker.TERMINAL_DATALINK_STATUSES:
                self.eligible.discard(identity)
                continue
            has_text = text.get("status") == "available" or (
                text.get("status") in {"terminal_error", "retryable_error"} and text.get("usable_abstract"))
            if not has_text or not text.get("extraction_complete"):
                self.eligible.discard(identity)
                continue
            if pub.get("pmid"):
                graph = graphs.get(str(pub["pmid"]), {})
                if graph.get("status") not in {"available", "no_data"} or any(
                    summaries.get(str(uid), {}).get("status") not in {"available", "no_data"}
                    for uid in graph.get("target_uids", ())
                ):
                    self.eligible.discard(identity)
        self.settled = set()
        self.excluded = set()
        self.unresolved = {key for key in self.by_study if key.startswith(("geo:GSM", "geo:GDS"))}
        self.refresh(store, self.by_study)

    def refresh(self, store, keys):
        if self.strict:
            keys = set(keys)
            # Conversion notifications arrive under the GSE. Resolve an initially
            # pending sample or dataset before choosing affected papers.
            for raw, roots in review_metadata.resolve_studies(store, self.unresolved).items():
                papers = self.by_study.pop(raw)
                for root in roots:
                    self.by_study[root].update(papers)
                for paper in papers:
                    self.studies[paper].discard(raw)
                    self.studies[paper].update(roots)
                self.unresolved.discard(raw)
                keys.update(roots)
            self.excluded.difference_update(keys)
            self.excluded.update(review_metadata.exclusions(store, keys))
            self.settled.difference_update(keys)
            self.settled.update(review_metadata.complete_attempts(store, keys))
            return keys
        states = store.item_states("metadata_conversion", keys)
        self.settled.difference_update(keys)
        self.settled.update(k for k, s in states.items() if s["status"] in {"available", "no_data"})
        self.settled.update(excluded_keys(store))
        return keys

    def ready(self, papers):
        if self.strict:
            return {p for p in papers if p in self.eligible and self.studies[p] - self.excluded
                    and self.studies[p] - self.excluded <= self.settled}
        return {p for p in papers if p in self.eligible and self.studies[p] <= self.settled}

    def selection(self, papers):
        indices = sorted({i for p in papers for i in self.by_publication[p]})
        return [{**self.records[i], "publications": [
            pub for pub in self.records[i]["publications"]
            if self.identity(pub) in papers
        ]} for i in indices]


def _study_key(collector, row, repositories):
    repo = collector.metadata_repository(row, repositories)
    accession = str(row["datalink_id"]).upper()
    if repo is None or (repo == "geo" and not accession.startswith("GSE")):
        return None
    return f"{repo}:{accession}"


def collect_known_studies(store, factory, repositories, publications=None, finished=lambda: False):
    """Convert cached, resolved studies in discovery order. Each item rechecks its own lock."""
    collector = factory.build_collector()
    from ThematicAtlases.runtime.views import CheckpointViews
    rows = CheckpointViews(store).discovery(publications=publications, wrapper=factory.epmc_wrapper_factory())
    known = collector.filter_accessions(rows, repositories)
    # Resolve previously mapped GEO samples/series through the ordinary cached
    # path. The later live discovery pass retains ownership of new links.
    groups = defaultdict(list)
    for row in known:
        groups[collector.metadata_repository(row, repositories)].append(row)
    ordered = []
    for repo, group in groups.items():
        if repo == "geo":
            from ThematicAtlases.integrations.geo import GEOWrapper
            group = GEOWrapper()._resolve_records(group, store, cached_only=True)
        for ordinal, row in enumerate(group):
            ordered.append((ordinal, row))
    keys = [_study_key(collector, row, repositories) for _, row in ordered]
    existing = store.item_states("metadata_conversion", keys)
    excluded = excluded_keys(store)
    from ThematicAtlases.runtime.metadata_recovery import current_retry_scope
    scope = current_retry_scope(store)
    recover = scope.selected if scope else {}
    seen = set()
    logger.info("Known-study conversion pass candidates=%d", len(set(keys) - {None} - set(existing) - excluded))
    for key, (ordinal, row) in zip(keys, ordered):
        if finished():
            break
        status = existing.get(key, {}).get("status")
        if not key or key in seen or key in excluded or (status not in {None, "pending", "retryable_error"} and key not in recover):
            continue
        seen.add(key)
        repo = collector.metadata_repository(row, repositories)
        collector.collect_accession_metadata(
            jsons=[{**row, "_atlas_prefetch_ordinal": ordinal}],
            metadata_repositories=[repo], checkpoint_store=store,
        )


class CollectionOverlap:
    def __init__(self, store, factory, repositories, options):
        self.store = store
        self.factory = factory
        self.repositories = repositories
        self.options = options
        self.changed = set()
        self.condition = Condition()
        self.stopping = Event()
        self.cancelled = Event()
        self.discovery_done = Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atlas-collection")
        self.task = None

    def start_known(self, publications):
        if self.task is not None:
            return
        self.task = self.pool.submit(copy_context().run, collect_known_studies, self.store,
                                     self.factory, self.repositories, publications, self.discovery_done.is_set)

    def finish_discovery(self):
        self.discovery_done.set()
        if self.task is not None:
            self.task.result()
            self.task = None

    def start_review(self, rows):
        if self.options is not None:
            self.store.set_meta("pipeline_position", {"early_review": True})
            self.task = self.pool.submit(copy_context().run, self.review, rows)

    def notify(self, key):
        with self.condition:
            self.changed.add(key)
            self.condition.notify()

    def review(self, rows):
        from ThematicAtlases.filterer.resume import TracePublicationReviewResumer
        from .worker import stage_worker_activity_lock, StageWorkerBusy
        collector = self.factory.build_collector()
        reviewer = self.factory.build_reviewer(cancelled=self.cancelled.is_set)
        filterer = self.factory.build_filterer(reviewer)
        model = self.options["reviewer"]
        try:
            with stage_worker_activity_lock(self.store.path.parent, "review"):
                frontier = PublicationFrontier(rows, collector, self.repositories, self.store)
                waiting = frontier.ready(frontier.eligible)
                queue = sorted(waiting)
                logger.info("Early review candidates=%d linked_papers=%d", len(queue), len(frontier.studies))
                while not self.stopping.is_set():
                    with self.condition:
                        self.condition.wait_for(lambda: queue or self.changed or self.stopping.is_set())
                        changed, self.changed = self.changed, set()
                    if self.stopping.is_set():
                        break
                    if changed:
                        changed = frontier.refresh(self.store, changed)
                        affected = {p for k in changed for p in frontier.by_study.get(k, ())}
                        for p in sorted(frontier.ready(affected) - waiting):
                            waiting.add(p)
                            heapq.heappush(queue, p)
                    if not queue:
                        continue
                    paper = heapq.heappop(queue)
                    waiting.remove(paper)
                    if paper not in frontier.ready({paper}):
                        continue
                    selected = frontier.selection({paper})
                    with reference_scope(self.store):
                        projected = collector.available_accession_metadata(selected, self.repositories, self.store)
                    ready = TracePublicationReviewResumer._resolved_metadata_publications(
                        accessions=projected, filterer=filterer, defer_metadata_errors=True)
                    if not ready or self.stopping.is_set():
                        continue
                    texts = filterer.collect_publication_texts(ready, checkpoint_store=self.store)
                    attached = filterer.accessions_with_publication_text_refs(ready, texts)
                    if texts and not self.stopping.is_set():
                        if model is None:
                            model = reviewer._reviewer(max_review_criteria=self.options["max_review_criteria"])
                        from agentic_curator.curators.thematic_reviewer import fibrosis_policy
                        theme = self.options.get('theme')
                        reviewer.review_publication_texts(
                            publication_texts=texts, contexts=reviewer.publication_review_contexts(
                                attached, **({"theme": theme} if fibrosis_policy.applies(theme) else {}), **({"complete_metadata": True} if frontier.strict else {})),
                            checkpoint_store=self.store, **{**self.options, "reviewer": model})
        except StageWorkerBusy:
            logger.info("Existing review worker owns this trace")

    def close(self, *, interrupted=False):
        if interrupted:
            self.cancelled.set()
        self.discovery_done.set()
        with self.condition:
            self.stopping.set()
            self.condition.notify_all()
        try:
            if self.task is not None:
                self.task.result()
        finally:
            self.pool.shutdown(wait=True)
            self.store.set_meta("pipeline_position", {"early_review": False})


@contextmanager
def managed_collection(store, factory, repositories, *, enabled, review_options):
    mode = runner_mode()
    overlap = mode == "overlap" or (mode is None and os.getenv("TA_COLLECTION_OVERLAP") == "1")
    if not enabled or store is None or factory is None or not overlap:
        yield
        return
    session = CollectionOverlap(store, factory, repositories, review_options)
    token = _current.set(session)
    try:
        yield
    except BaseException:
        session.close(interrupted=True)
        raise
    else:
        session.close()
    finally:
        _current.reset(token)
