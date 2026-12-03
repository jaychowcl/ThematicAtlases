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
        from ThematicAtlases.runtime import settled_review
        self.trial = settled_review.settings(store)
        self.store = store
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
        self.route_blockers = {}
        for pub in pubs.values():
            identity = self.identity(pub)
            ref = text_key(pub)
            text = texts.get(ref, {})
            if self.trial and links.get(ref, {}).get("status") not in {"available","no_data"}:
                self.route_blockers[identity] = "publication links unsettled: " + ref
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
                    self.route_blockers[identity] = "GEO graph or referenced summary unsettled"
                    self.eligible.discard(identity)
        self.text_states = {self.identity(p):texts.get(text_key(p), {}) for p in pubs.values()}
        self.routes = defaultdict(set)
        if self.trial:
            self.collector, self.repositories = collector, repositories
            for pub in pubs.values():
                ref, key = self.identity(pub), text_key(pub)
                self.routes["publication_text", key].add(ref)
                self.routes["datalinks", key].add(ref)
                pmid = str(pub.get("pmid") or "")
                self.routes["pubmed_gds_links", pmid].add(ref)
                for uid in graphs.get(pmid, {}).get("target_uids", ()):
                    self.routes["gds_summaries", str(uid)].add(ref)
        if self.trial:
            # Discovery status can change. The authoritative per-paper check runs on dequeue.
            self.eligible = set(self.studies)
        self.settled = set()
        self.attempts = {}
        self.excluded = set()
        self.unresolved = {key for key in self.by_study if key.startswith(("geo:GSM", "geo:GDS"))}
        self.original_studies = {ref:set(keys) for ref,keys in self.studies.items()}
        self.indirect = {key for key in self.by_study if key.startswith(("geo:GSM", "geo:GDS"))
                         or key.split(":",1)[0] not in (repositories or ())}
        self.refresh(store, self.by_study)
        if self.trial:
            self.record_readiness(self.studies)

    def refresh(self, store, keys):
        if self.strict:
            keys = set(keys)
            # Conversion notifications arrive under the GSE. Resolve an initially
            # pending sample or dataset before choosing affected papers.
            if self.trial:
                resolutions = review_metadata.resolve_studies(store, self.indirect)
                previous = self.studies
                self.by_study = defaultdict(set)
                self.studies = {ref:{root for key in sources for root in resolutions.get(key,{key})}
                                for ref,sources in self.original_studies.items()}
                for ref, roots in self.studies.items():
                    if roots != previous.get(ref):
                        keys.update(roots)
                    for root in roots:
                        self.by_study[root].add(ref)
                self.unresolved.clear()
                if not self.settled:
                    keys.update(self.by_study)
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
            complete = review_metadata.complete_attempts(store, keys)
            self.attempts.update(complete)
            self.settled.update(complete)
            return keys
        states = store.item_states("metadata_conversion", keys)
        self.settled.difference_update(keys)
        self.settled.update(k for k, s in states.items() if s["status"] in {"available", "no_data"})
        self.settled.update(excluded_keys(store))
        return keys

    def collection_changes(self, revision):
        from ThematicAtlases.runtime.settled_review import inspect_paper
        with self.store._connection() as db:
            changes = list(db.execute("SELECT stage,key,revision FROM review_discovery_changes WHERE revision>? ORDER BY revision", (revision,)))
        refs, studies = set(), set()
        for stage, key, revision in changes:
            if stage in {"metadata_conversion", "species_screen"}:
                studies.add(key)
            elif stage == "geo_resolution":
                studies.add("geo:" + key)
            else:
                refs.update(self.routes[stage,key])
                if stage == "pubmed_gds_links":
                    graph = self.store.get(stage, key)
                    for uid in ((graph or {}).get("payload") or {}).get("target_uids", ()):
                        self.routes["gds_summaries",str(uid)].update(self.routes[stage,key])
        for ref in refs:
            proof = inspect_paper(self.store, ref)
            if proof.rows is not None:
                links = review_metadata.study_links(proof.rows, self.collector, self.repositories).get(ref,set())
                studies.update(links | self.original_studies.get(ref,set()))
                self.original_studies[ref] = links
                self.indirect.update(k for k in links if k.startswith(("geo:GSM","geo:GDS"))
                                     or k.split(":",1)[0] not in self.repositories)
        return revision, refs, studies

    def record_readiness(self, papers):
        from ThematicAtlases.runtime.settled_review import record_admission
        reasons = []
        for ref in papers:
            text = self.text_states.get(ref,{})
            missing = self.studies[ref] - self.excluded - self.settled
            if (text.get("status") in {"pending","retryable_error","no_data"} or text.get("retry_at") is not None
                    or not text.get("extraction_complete") or not text.get("extraction_enabled")):
                reason = "publication text or extraction unsettled"
            elif ref in self.route_blockers:
                reason = self.route_blockers[ref]
            elif missing:
                reason = "incomplete or unresolved study: " + ", ".join(sorted(missing))
            elif not self.studies[ref] - self.excluded:
                reason = "no linked in-scope study"
            else:
                reason = "awaiting verification of collected evidence"
            reasons.append((ref,reason))
        record_admission(self.store,reasons)

    def ready(self, papers):
        candidates = self.candidates(papers)
        if self.trial:
            from ThematicAtlases.runtime.settled_review import inspect_paper
            return {p for p in candidates if inspect_paper(self.store,p).ready}
        return candidates

    def trial_order(self, papers):
        if not self.trial:
            return {}
        # Choose affordable representatives of each stratum before spending a paper slot.
        # SQLite incremental blobs expose inline payload length without decoding their data.
        weights = {}
        with self.store._connection() as db:
            for study in {s for ref in papers for s in self.studies[ref] - self.excluded}:
                attempt = self.attempts.get(study)
                size = db.execute("SELECT sum(size) FROM checkpoint_streams WHERE attempt=? AND stream LIKE 'package/%'",
                                  (attempt,)).fetchone()[0]
                if size is None:
                    row = db.execute("SELECT rowid FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?",
                                     (study,)).fetchone()
                    if row:
                        with db.blobopen("checkpoint_items", "payload", row[0], readonly=True) as blob:
                            size = len(blob)
                weights[study] = size or 0
        costs = {ref:sum(weights[s] for s in self.studies[ref] - self.excluded)
                 + (self.text_states.get(ref, {}).get("text_chars") or 0) for ref in papers}
        ordered = sorted(papers, key=lambda ref:(costs[ref],ref))
        chosen = []
        from ThematicAtlases.runtime.settled_review import final_only, inspect_paper
        for predicate in (lambda ref:self.text_states[ref].get("full_text_status")=="available",
                          lambda ref:self.text_states[ref].get("usable_abstract"),
                          lambda ref:len(self.studies[ref]-self.excluded)>1,
                          lambda ref:costs[ref]>160000):
            match = next((p for p in ordered if p not in chosen and predicate(p)
                          and not final_only(self.store, "direct:" + p) and inspect_paper(self.store,p).ready), None)
            if match:
                chosen.append(match)
        return {ref:index for index,ref in enumerate([*chosen,*[p for p in ordered if p not in chosen]])}

    def candidates(self, papers):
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


def collect_known_studies(store, factory, repositories, publications=None, finished=lambda: False, *, review_session=None):
    """Convert cached, resolved studies in discovery order. Each item rechecks its own lock."""
    collector = factory.build_collector()
    from ThematicAtlases.runtime.views import CheckpointViews
    rows = CheckpointViews(store).discovery(publications=publications, wrapper=factory.epmc_wrapper_factory())
    known = collector.filter_accessions(rows, repositories)
    if review_session is not None:
        review_metadata.record_links(store, known, collector, repositories)
        review_session.start_review(known)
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
    import os
    from ThematicAtlases.runtime.runner import runner_mode
    width = 2 if (runner_mode()!='sequential' and os.environ.get('TA_METADATA_WORKERS')=='2'
                  and os.environ.get('SCIENTIFIC_PROVIDER_SHARED_LIMITS')=='atlas') else 1
    prefetch = width==1 and os.environ.get('TA_GEO_PREFETCH')=='1'
    pending, previous_repo = [], None
    def flush():
        if prefetch and len(pending)==2 and previous_repo=='geo':
            from ThematicAtlases.integrations.study_scheduling import prefetch_geo
            prefetch_geo(pending,store,collector,finished)
        else:
            collector.collect_accession_metadata(jsons=list(pending),metadata_repositories=[previous_repo],checkpoint_store=store)
        pending.clear()
    for key, (ordinal, row) in zip(keys, ordered):
        if finished():
            break
        status = existing.get(key, {}).get("status")
        if not key or key in seen or key in excluded or (status not in {None, "pending", "retryable_error"} and key not in recover):
            continue
        seen.add(key)
        repo = collector.metadata_repository(row, repositories)
        if pending and previous_repo != repo:
            flush()
        previous_repo = repo
        pending.append({**row, "_atlas_prefetch_ordinal": ordinal})
        if len(pending) >= (2 if prefetch else width):
            flush()
    if pending and not finished():
        flush()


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
            from ThematicAtlases.runtime.settled_review import settings
            if settings(self.store) and self.store.get_meta("fibrosis_review_pause"):
                return
            self.store.set_meta("pipeline_position", {"early_review": True, "early_review_state":"running"})
            self.task = self.pool.submit(copy_context().run, self._supervise, rows)

    def _supervise(self, rows):
        from ThematicAtlases.runtime.settled_review import settings
        from ThematicAtlases.runtime.review_trial import Trial
        from ThematicAtlases.runtime.review_usage import ReviewLimit
        if not settings(self.store):
            return self.review(rows)
        try:
            self.review(rows)
        except ReviewLimit as error:
            Trial(self.store).pause(str(error))
            logger.info("Early review paused: %s", error)
        except Exception as error:
            Trial(self.store).pause(f"Review worker failed: {type(error).__name__}")
            logger.exception("Early review worker failed")
        finally:
            if not self.store.get_meta("fibrosis_review_pause"):
                self.store.set_meta("pipeline_position", {"early_review": False,"early_review_state":"stopped"})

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
                waiting = frontier.candidates(frontier.eligible)
                ranks = frontier.trial_order(waiting)
                queue = [(ranks.get(p,0),p) for p in waiting]
                heapq.heapify(queue)
                revision = 0
                logger.info("Early review candidates=%d linked_papers=%d", len(queue), len(frontier.studies))
                while not self.stopping.is_set():
                    with self.condition:
                        self.condition.wait_for(lambda: queue or self.changed or self.stopping.is_set(),
                                                timeout=5 if frontier.trial else None)
                        changed, self.changed = self.changed, set()
                    if self.stopping.is_set():
                        break
                    affected = set()
                    if frontier.trial:
                        if self.store.get_meta("fibrosis_review_pause"):
                            return
                        revision, affected, collected = frontier.collection_changes(revision)
                        changed.update(collected)
                    if changed or affected:
                        changed = frontier.refresh(self.store, changed)
                        affected.update(p for k in changed for p in frontier.by_study.get(k, ()))
                        if frontier.trial:
                            frontier.record_readiness(affected)
                        for p in sorted(frontier.candidates(affected) - waiting):
                            waiting.add(p)
                            heapq.heappush(queue, (ranks.get(p,len(ranks)),p))
                    if not queue:
                        continue
                    _, paper = heapq.heappop(queue)
                    waiting.remove(paper)
                    if paper not in frontier.candidates({paper}):
                        continue
                    selected = frontier.selection({paper})
                    if frontier.trial:
                        from ThematicAtlases.runtime.settled_review import inspect_paper, final_only
                        if final_only(self.store, f"{self.options['strategy']}:{paper}"):
                            continue
                        proof = inspect_paper(self.store,paper)
                        from ThematicAtlases.runtime.settled_review import record_admission
                        record_admission(self.store, [(paper, proof.reason or "settled")])
                        if not proof.ready:
                            continue
                        if proof.rows is not None:
                            selected = proof.rows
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
