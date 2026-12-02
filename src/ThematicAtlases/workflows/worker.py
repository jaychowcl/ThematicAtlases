from __future__ import annotations

from contextlib import contextmanager, ExitStack
from ThematicAtlases.runtime.runner import RunnerBusy as StageWorkerBusy, stage_runner
from ThematicAtlases.runtime.checkpoint import ConversionCheckpointError
from ThematicAtlases.runtime.metadata_recovery import metadata_work_state, metadata_retry_scope, current_retry_scope, METADATA_ACTIONABLE
import fcntl
import hashlib
from pathlib import Path
import time

from ThematicAtlases.integrations.pmc_text import ACCESS_BATCH_SIZE, legacy_xml_failure
from ThematicAtlases.integrations.magetab import SourceEvidenceCompatibilityError
from ThematicAtlases.checkpoint import CheckpointItemLockTimeout, CheckpointStore
from ThematicAtlases.run_archive import workflow_activity_lock
from ThematicAtlases.trace import DevTraceWriter


WORKER_STAGES = ("text", "graph", "metadata", "review")
TERMINAL_CHECKPOINT_STATUSES = frozenset(
    {"available", "no_data", "terminal_error"}
)
REVIEWABLE_METADATA_STATUSES = frozenset(
    {"available", "partial", "unavailable", "unsupported"}
)


class TraceStageWorker:
    """Select and advance one stable stage frontier in an existing trace."""

    TERMINAL_DATALINK_STATUSES = frozenset({"available", "no_data"})

    def __init__(
        self,
        *,
        epmc_wrapper_factory=None,
        collector_factory=None,
        publication_text_reviewer_factory=None,
    ) -> None:
        self._uses_default_epmc = epmc_wrapper_factory is None
        self._trace_factory = None
        if epmc_wrapper_factory is None:
            from ThematicAtlases.wrappers.epmc import EuropePMCWrapper

            epmc_wrapper_factory = EuropePMCWrapper
        self._epmc_wrapper_factory = epmc_wrapper_factory
        self._collector_factory = collector_factory
        self._publication_text_reviewer_factory = publication_text_reviewer_factory
        self._cancellation_check = None

    @stage_runner("worker")
    def resume(
        self,
        trace_dir: str | Path,
        *,
        stage: str,
        item_limit: int | None = None,
        cancelled=None,
    ) -> dict:
        if stage not in WORKER_STAGES:
            raise ValueError("worker stage must be one of: " + ", ".join(WORKER_STAGES))
        if item_limit is not None and (
            isinstance(item_limit, bool)
            or not isinstance(item_limit, int)
            or item_limit <= 0
        ):
            raise ValueError("item_limit must be a positive integer")
        directory = Path(trace_dir)
        self._cancellation_check = cancelled
        self._stage = stage
        trace = DevTraceWriter.existing(directory)
        from ThematicAtlases.bootstrap import runtime_factory_for_manifest
        self._trace_factory = runtime_factory_for_manifest(self._read_manifest(directory))
        if self._uses_default_epmc:
            self._epmc_wrapper_factory = self._trace_factory.epmc_wrapper_factory
        store = CheckpointStore(
            directory / "atlas_run.sqlite3",
            default_item_lock_timeout_seconds=2.0,
        )
        with stage_worker_locks(directory, stage):
            trace.run_store.record_event(
                directory.name,
                "stage_worker_started",
                stage=stage,
                detail={"contract_version": "1.0", "item_limit": item_limit},
            )
            if not self._worker_allowed(store):
                result = self._summary(
                    stage=stage,
                    selected_count=0,
                    completed_count=0,
                    deferred_count=0,
                    yielded_to_main=True,
                    store=store,
                )
            else:
                publications = self.eligible_publications(directory)
                with metadata_retry_scope(store):
                    result = self._run_stage(
                        stage=stage,
                        publications=publications,
                        directory=directory,
                        store=store,
                        item_limit=item_limit,
                    )
            trace.write(f"incremental_{stage}_progress.json", result)
            trace.run_store.record_event(
                directory.name,
                (
                    "stage_worker_interrupted"
                    if result.get("interrupted")
                    else "stage_worker_completed"
                ),
                stage=stage,
                detail=result,
            )
            return result

    def _run_stage(
        self, *, stage, publications, directory, store, item_limit=None
    ) -> dict:
        if stage == "text":
            frontier = self._text_frontier(publications, store)
            incomplete = (
                0
                if self._cancelled()
                else sum(
                    not self._text_publication_complete(store, publication)
                    for publication in publications
                )
            )
            selected = [] if self._cancelled() else frontier[:item_limit]
            return self._run_text(
                selected,
                store,
                scanned=len(publications),
                actionable=len(frontier),
                cooldown_deferred=max(incomplete - len(frontier), 0),
            )
        if stage == "graph":
            frontier = self._graph_frontier(publications, store)
            incomplete = (
                0
                if self._cancelled()
                else sum(
                    not self._graph_publication_complete(store, publication)
                    for publication in publications
                )
            )
            selected = [] if self._cancelled() else frontier[:item_limit]
            return self._run_graph(
                selected,
                store,
                scanned=len(publications),
                actionable=len(frontier),
                cooldown_deferred=max(incomplete - len(frontier), 0),
            )
        if stage == "metadata":
            return self._run_metadata(publications, store, item_limit=item_limit)
        return self._run_review(
            directory,
            publications,
            store,
            item_limit=item_limit,
        )

    def _run_text(
        self, publications, store, *, scanned=None, actionable=None,
        cooldown_deferred=0,
    ) -> dict:
        wrapper = self._epmc_wrapper_factory()
        completed = 0
        deferred = 0
        yielded = False
        for index, publication in enumerate(publications):
            if not self._continue_work(store):
                yielded = not self._worker_allowed(store)
                break
            try:
                import inspect
                if index % ACCESS_BATCH_SIZE == 0 and len(publications) - index > 1 and hasattr(wrapper, "prepare_pmc_access"):
                    wrapper.prepare_pmc_access(publications[index:index + ACCESS_BATCH_SIZE], store)
                    if not self._continue_work(store):
                        yielded = not self._worker_allowed(store)
                        break
                options = {"checkpoint_store": store}
                if "extract_accessions" in inspect.signature(wrapper.collect_publication_texts).parameters:
                    options["extract_accessions"] = self._read_manifest(store.path.parent).get("scrape_fulltext_accessions", True)
                wrapper.collect_publication_texts([publication], **options)
                if self._text_publication_complete(store, publication):
                    completed += 1
                else:
                    deferred += 1
            except (CheckpointItemLockTimeout, TimeoutError):
                deferred += 1
            except Exception:
                deferred += 1
        interrupted = self._cancelled()
        if yielded or interrupted:
            deferred += max(0, len(publications) - completed - deferred)
        metrics = self._provider_metrics(wrapper)
        return self._summary(
            stage="text",
            selected_count=len(publications),
            completed_count=completed,
            deferred_count=deferred,
            yielded_to_main=yielded,
            store=store,
            scanned=scanned,
            actionable=actionable,
            interrupted=interrupted,
            cooldown_deferred=cooldown_deferred,
            **metrics,
        )

    def _run_graph(
        self, publications, store, *, scanned=None, actionable=None,
        cooldown_deferred=0,
    ) -> dict:
        wrapper = None
        if not publications:
            completed = 0
            deferred = 0
        else:
            wrapper = self._epmc_wrapper_factory()
            try:
                wrapper.accessions_from_link_graph(
                    publications,
                    checkpoint_store=store,
                    continue_predicate=lambda: self._continue_work(store),
                )
                completed = sum(
                    1
                    for publication in publications
                    if self._graph_publication_complete(store, publication)
                )
                deferred = len(publications) - completed
            except (CheckpointItemLockTimeout, TimeoutError):
                completed = 0
                deferred = len(publications)
        metrics = self._provider_metrics(wrapper)
        return self._summary(
            stage="graph",
            selected_count=len(publications),
            completed_count=completed,
            deferred_count=deferred,
            yielded_to_main=not self._worker_allowed(store),
            store=store,
            scanned=scanned,
            actionable=actionable,
            interrupted=self._cancelled(),
            cooldown_deferred=cooldown_deferred,
            **metrics,
        )

    def _run_metadata(self, publications, store, *, item_limit=None) -> dict:
        collector = self._collector()
        scanned_accessions = self._merged_accessions(publications, store)
        accessions = []
        reused = 0
        cooldown_deferred = 0
        terminal_failures = 0
        for accession in scanned_accessions:
            if self._cancelled():
                break
            state = self._metadata_accession_state(collector, accession, store)
            if state == 'cooldown':
                cooldown_deferred += 1
            elif state == 'terminal_error':
                terminal_failures += 1
            elif state in METADATA_ACTIONABLE:
                accessions.append(accession)
            else:
                reused += 1
        accessions = self._prioritized_metadata_frontier(accessions, store)
        actionable = len(accessions)
        if self._cancelled():
            accessions = []
        elif item_limit is not None:
            accessions = accessions[:item_limit]
        completed = 0
        deferred = 0
        yielded = False
        for accession in accessions:
            if not self._continue_work(store):
                yielded = not self._worker_allowed(store)
                break
            try:
                records = collector.collect_accession_metadata(
                    jsons=[accession],
                    metadata_repositories=self._manifest_repositories(store.path.parent),
                    checkpoint_store=store,
                )
                statuses = {
                    str(record.get("metadata_status") or "").lower()
                    for record in records
                }
                if statuses and statuses <= REVIEWABLE_METADATA_STATUSES:
                    completed += 1
                else:
                    deferred += 1
            except (CheckpointItemLockTimeout, TimeoutError):
                deferred += 1
            except (SourceEvidenceCompatibilityError, ConversionCheckpointError):
                raise
            except Exception:
                deferred += 1
        interrupted = self._cancelled()
        if yielded or interrupted:
            deferred += max(0, len(accessions) - completed - deferred)
        metrics = self._provider_metrics(collector)
        return self._summary(
            stage="metadata",
            selected_count=len(accessions),
            completed_count=completed,
            deferred_count=deferred,
            yielded_to_main=yielded,
            store=store,
            scanned=len(scanned_accessions),
            actionable=actionable,
            interrupted=interrupted,
            cooldown_deferred=cooldown_deferred,
            terminal_failures=terminal_failures,
            reused=reused,
            **metrics,
        )

    def _metadata_accession_actionable(self, collector, accession, store) -> bool:
        return self._metadata_accession_state(collector, accession, store) in METADATA_ACTIONABLE

    def _metadata_accession_state(self, collector, accession, store):
        key = self._metadata_key(accession)
        stage = self._metadata_stage(accession)
        saved = store.get(stage, key, summary=True)
        if stage == "metadata_conversion":
            from ThematicAtlases.runtime import conversion_scope
            taxon = conversion_scope.policy_taxon(store)
            if conversion_scope.is_exclusion(conversion_scope.decision_for(store, key, taxon), taxon):
                return 'species_excluded'
        if stage == "metadata_conversion" and hasattr(collector, "metadata_handler"):
            repository = collector.metadata_repository(accession, self._manifest_repositories(store.path.parent))
            if repository:
                handler = collector.metadata_handler(repository)
                conversion = getattr(handler, "_conversion", None)
                if conversion is not None:
                    compatible = conversion_scope.compatible(store, key, saved, conversion.input_hash)
                    return metadata_work_state(saved, compatible=compatible, key=key,
                                               scope=current_retry_scope(store), allow_provider_recovery=True)
        available = getattr(collector, 'available_accession_metadata', None)
        compatible = True
        if callable(available):
            try:
                records = available(jsons=[accession], metadata_repositories=self._manifest_repositories(store.path.parent), checkpoint_store=store)
            except SourceEvidenceCompatibilityError:
                raise
            except Exception:
                return 'pending'
            statuses = {str(record.get('metadata_status') or 'missing').casefold() for record in records}
            # The collector projects only compatible conversions. A pending
            # projection therefore also exposes changed conversion identities.
            compatible = not bool(statuses & {'pending', 'missing'})
            if saved is None and statuses and statuses <= REVIEWABLE_METADATA_STATUSES:
                return 'reused'
        return metadata_work_state(saved, compatible=compatible, key=key,
                                   scope=current_retry_scope(store), allow_provider_recovery=True)

    def _prioritized_metadata_frontier(self, accessions, store):
        prioritized = []
        for ordinal, accession in enumerate(accessions):
            if self._cancelled():
                break
            checkpoint = store.get(
                self._metadata_stage(accession),
                self._metadata_key(accession), summary=True,
            )
            prioritized.append(
                (
                    0
                    if checkpoint and checkpoint["status"] == "retryable_error"
                    else 1,
                    ordinal,
                    accession,
                )
            )
        return [accession for _priority, _ordinal, accession in sorted(prioritized)]

    @staticmethod
    def _metadata_stage(accession) -> str:
        return "geo_resolution" if str(accession.get("datalink_id", "")).upper().startswith(("GSM", "GDS")) else "metadata_conversion"

    @staticmethod
    def _metadata_key(accession) -> str:
        identity = str(accession.get("datalink_id") or "").upper()
        if identity.startswith(("GSM", "GDS")):
            return identity
        repository = "arrayexpress" if identity.startswith("E-") else "geo"
        return f"{repository}:{identity}"

    def _run_review(
        self, directory, publications, store, *, item_limit=None
    ) -> dict:
        terminal_publications = []
        for publication in publications:
            if self._cancelled():
                break
            if self._review_discovery_terminal(store, publication):
                terminal_publications.append(publication)
        publications = terminal_publications
        if self._cancelled():
            return self._summary(
                stage="review",
                selected_count=0,
                completed_count=0,
                deferred_count=0,
                yielded_to_main=False,
                store=store,
                scanned=len(publications),
                actionable=0,
                interrupted=True,
                claimed=0,
                reused=0,
                remaining_actionable=0,
            )
        reviewer = self._publication_text_reviewer()
        publication_keys = [self.review_publication_key(item) for item in publications]
        accessions = self._merged_accessions(publications, store)
        if self._cancelled():
            return self._summary(
                stage="review",
                selected_count=0,
                completed_count=0,
                deferred_count=0,
                yielded_to_main=False,
                store=store,
                scanned=len(publications),
                actionable=0,
                interrupted=True,
                claimed=0,
                reused=0,
                remaining_actionable=0,
            )
        paused = self._explicitly_paused(store)
        result = reviewer.resume(
            directory,
            require_resolved_metadata=True,
            collect_metadata=False,
            defer_metadata_errors=True,
            require_main_datalinks_phase=not paused,
            publication_limit=None,
            review_action_limit=item_limit,
            cancelled=self._cancellation_check,
            snapshot_accessions=accessions,
            publication_keys=publication_keys,
            item_lock_timeout_seconds=2.0,
        )
        metadata = result.get("metadata_summary", {})
        snapshot_selected = int(
            metadata.get("selected_publication_count", len(publications))
        )
        reviewed = len(result.get("publication_texts") or {})
        action_count = int(
            metadata.get("review_action_count", snapshot_selected)
        )
        completed_actions = int(
            metadata.get("review_completed_action_count", reviewed)
        )
        selected = action_count
        prerequisite_deferred = int(
            metadata.get("deferred_publication_count", 0)
        ) + int(metadata.get("publication_text_deferred_count", 0)) + int(
            metadata.get("publication_text_timeout_count", 0)
        )
        deferred = prerequisite_deferred + int(
            metadata.get("review_deferred_count", 0)
        ) + int(metadata.get("review_timeout_count", 0))
        metrics = {
            "provider_attempts": int(metadata.get("provider_attempts", 0)),
            "retry_count": int(metadata.get("retry_count", 0)),
            "rate_wait_seconds": float(metadata.get("rate_wait_seconds", 0.0)),
        }
        return self._summary(
            stage="review",
            selected_count=selected,
            completed_count=completed_actions,
            deferred_count=deferred,
            yielded_to_main=bool(metadata.get("yielded_to_main")),
            store=store,
            scanned=len(publications),
            actionable=int(metadata.get("review_actionable_count", action_count)),
            prerequisite_deferred=prerequisite_deferred,
            cooldown_deferred=int(
                metadata.get("review_cooldown_deferred_count", 0)
            ),
            interrupted=self._cancelled(),
            claimed=action_count,
            reused=int(metadata.get("review_reused_count", 0)),
            remaining_actionable=int(
                metadata.get("review_remaining_actionable_count", 0)
            ),
            **metrics,
        )

    def _merged_accessions(self, publications, store) -> list[dict]:
        from ThematicAtlases.runtime.views import CheckpointViews
        manifest = self._read_manifest(store.path.parent)
        merged = CheckpointViews(store, manifest).discovery(
            wrapper=self._epmc_wrapper_factory(), publications=publications)
        return self._collector().filter_accessions(
            merged, metadata_repositories=manifest.get("metadata_repositories"))

    def _collector(self):
        if self._collector_factory is not None:
            return self._collector_factory()
        from ThematicAtlases.collector.collector import AtlasCollector

        return self._trace_factory.build_collector() if self._trace_factory else AtlasCollector()

    def _publication_text_reviewer(self):
        if self._publication_text_reviewer_factory is not None:
            return self._publication_text_reviewer_factory()
        from ThematicAtlases.filterer.review import PublicationTextReviewer

        return self._trace_factory.build_reviewer(cancelled=self._cancellation_check) if self._trace_factory else PublicationTextReviewer(cancelled=self._cancellation_check)

    @staticmethod
    def _read_manifest(directory: Path) -> dict:
        import json

        with open(directory / "00_run_manifest.json", encoding="utf-8") as handle:
            return json.load(handle)

    def _manifest_repositories(self, directory: Path):
        return self._read_manifest(directory).get("metadata_repositories")

    @staticmethod
    def _graph_publication_complete(store, publication) -> bool:
        pmid = str(publication.get("pmid") or "")
        if not pmid:
            return True
        checkpoint = store.get("pubmed_gds_links", pmid)
        if (
            not checkpoint
            or checkpoint["status"] not in TERMINAL_CHECKPOINT_STATUSES
            or TraceStageWorker._legacy_transport_terminal(checkpoint)
        ):
            return False
        target_uids = (checkpoint.get("payload") or {}).get("target_uids", [])
        return all(
            bool(
                (summary := store.get("gds_summaries", str(uid)))
                and summary["status"] in TERMINAL_CHECKPOINT_STATUSES
            )
            for uid in target_uids
        )

    @staticmethod
    def _text_publication_complete(store, publication) -> bool:
        key = TraceStageWorker.publication_checkpoint_key(publication)
        checkpoint = store.get("publication_text", key)
        return bool(checkpoint and checkpoint["status"] in TERMINAL_CHECKPOINT_STATUSES
                    and not legacy_xml_failure(checkpoint)
                    and (checkpoint.get("payload") or {}).get("extraction_complete"))

    @classmethod
    def _review_discovery_terminal(cls, store, publication) -> bool:
        scrape = cls._read_manifest(store.path.parent).get("scrape_fulltext_accessions", True)
        text_ready = not scrape or cls._text_publication_complete(store, publication)
        if not text_ready:
            key = cls.publication_checkpoint_key(publication)
            row = store.item_states("publication_text", [key]).get(key, {})
            text_ready = bool(row.get("usable_abstract") and row.get("extraction_complete"))
        return text_ready and cls._graph_publication_complete(store, publication)

    def _text_frontier(self, publications, store):
        candidates = []
        for publication in publications:
            if self._cancelled():
                break
            if self._text_publication_actionable(store, publication):
                candidates.append(publication)
        return self._prioritized_frontier(
            candidates,
            store=store,
            stages=("publication_text",),
            key=lambda publication: self.publication_checkpoint_key(publication),
        )

    def _graph_frontier(self, publications, store):
        candidates = []
        for publication in publications:
            if self._cancelled():
                break
            if self._graph_publication_actionable(store, publication):
                candidates.append(publication)
        return self._prioritized_frontier(
            candidates,
            store=store,
            stages=("pubmed_gds_links",),
            key=lambda publication: str(publication.get("pmid") or ""),
        )

    def _prioritized_frontier(self, publications, *, store, stages, key):
        prioritized = []
        for ordinal, publication in enumerate(publications):
            if self._cancelled():
                break
            item_key = key(publication)
            due_retry = any(
                bool(
                    (checkpoint := store.get(stage, item_key))
                    and checkpoint["status"] == "retryable_error"
                )
                for stage in stages
            )
            prioritized.append((0 if due_retry else 1, ordinal, publication))
        return [publication for _priority, _ordinal, publication in sorted(prioritized)]

    @classmethod
    def _text_publication_actionable(cls, store, publication) -> bool:
        key = cls.publication_checkpoint_key(publication)
        checkpoint = store.get("publication_text", key)
        return cls._checkpoint_actionable(checkpoint) or bool(
            checkpoint and checkpoint["status"] == "terminal_error" and legacy_xml_failure(checkpoint)
        )

    @classmethod
    def _graph_publication_actionable(cls, store, publication) -> bool:
        pmid = str(publication.get("pmid") or "")
        if not pmid:
            return False
        link = store.get("pubmed_gds_links", pmid)
        if cls._legacy_transport_terminal(link or {}):
            return True
        if cls._checkpoint_actionable(link):
            return True
        return any(
            cls._checkpoint_actionable(store.get("gds_summaries", str(uid)))
            for uid in (link.get("payload") or {}).get("target_uids", [])
        ) if link else False

    @staticmethod
    def _checkpoint_actionable(checkpoint) -> bool:
        if checkpoint is None or checkpoint["status"] == "pending":
            return True
        if checkpoint["status"] != "retryable_error":
            return False
        retry_at = (checkpoint.get("payload") or {}).get("next_retry_at")
        try:
            return retry_at is None or float(retry_at) <= time.time()
        except (TypeError, ValueError):
            return True

    @staticmethod
    def _legacy_transport_terminal(checkpoint: dict) -> bool:
        return bool(
            checkpoint.get("status") == "terminal_error"
            and str(checkpoint.get("error_type") or "").casefold()
            in {
                "chunkedencodingerror",
                "contentdecodingerror",
                "incompleteread",
                "protocolerror",
                "connectionerror",
                "connecttimeout",
                "readtimeout",
                "timeout",
            }
        )

    @staticmethod
    def review_publication_key(publication: dict) -> tuple:
        return tuple(
            publication.get(key, "")
            for key in ("source", "epmc_id", "pmid", "pmcid", "doi")
        )

    @staticmethod
    def _explicitly_paused(store) -> bool:
        return store.get_meta("pipeline_position", {}).get("state") == "paused"

    def _worker_allowed(self, store) -> bool:
        from ThematicAtlases.runtime.settled_review import settings
        if getattr(self, "_stage", None) == "review" and settings(store):
            if store.get_meta("fibrosis_review_stop") or store.get_meta("fibrosis_review_pause"):
                return False
        if self._explicitly_paused(store):
            return True
        from .collection_overlap import review_phase
        position = store.get_meta("pipeline_position", {})
        if getattr(self, "_stage", None) == "review":
            from ThematicAtlases.runtime.review_metadata import required
            return review_phase(position, strict=required(store))
        return position.get("phase") == "datalinks"

    def _cancelled(self) -> bool:
        return bool(
            self._cancellation_check is not None
            and self._cancellation_check()
        )

    def _continue_work(self, store) -> bool:
        return self._worker_allowed(store) and not self._cancelled()

    @staticmethod
    def _provider_metrics(*roots) -> dict:
        """Sum distinct request counters exposed by worker-owned providers."""
        totals = {
            "provider_attempts": 0,
            "retry_count": 0,
            "rate_wait_seconds": 0.0,
        }
        seen = set()

        def visit(candidate) -> None:
            if candidate is None or id(candidate) in seen:
                return
            seen.add(id(candidate))
            metric_names = tuple(totals)
            if all(hasattr(candidate, name) for name in metric_names):
                totals["provider_attempts"] += int(candidate.provider_attempts)
                totals["retry_count"] += int(candidate.retry_count)
                totals["rate_wait_seconds"] += float(
                    candidate.rate_wait_seconds
                )
                return
            for attribute in ("_request_policy", "_link_graph_provider"):
                visit(getattr(candidate, attribute, None))

        for root in roots:
            visit(root)
        return totals

    @staticmethod
    def _summary(
        *, stage, selected_count, completed_count, deferred_count,
        yielded_to_main, store, scanned=None, actionable=None,
        prerequisite_deferred=0, cooldown_deferred=0,
        provider_attempts=0, retry_count=0, rate_wait_seconds=0.0,
        interrupted=False, claimed=None, reused=None,
        remaining_actionable=None, terminal_failures=0,
    ) -> dict:
        scanned = selected_count if scanned is None else int(scanned)
        actionable = selected_count if actionable is None else int(actionable)
        return {
            "contract_version": "1.0",
            "stage": stage,
            "selected_count": selected_count,
            "completed_count": completed_count,
            "deferred_count": deferred_count,
            "yielded_to_main": yielded_to_main,
            "interrupted": bool(interrupted),
            "scanned": scanned,
            "actionable": actionable,
            "claimed": selected_count if claimed is None else int(claimed),
            "reused": (
                max(
                    scanned
                    - actionable
                    - int(prerequisite_deferred)
                    - int(cooldown_deferred),
                    0,
                )
                if reused is None
                else int(reused)
            ),
            "terminal_failures": int(terminal_failures),
            "prerequisite_deferred": int(prerequisite_deferred),
            "cooldown_deferred": int(cooldown_deferred),
            "remaining_actionable": (
                max(actionable - completed_count, 0)
                if remaining_actionable is None
                else int(remaining_actionable)
            ),
            "provider_attempts": int(provider_attempts),
            "retry_count": int(retry_count),
            "rate_wait_seconds": float(rate_wait_seconds),
            "checkpoint_status_counts": store.stage_status_counts(),
        }

    def eligible_publications(self, trace_dir: str | Path) -> list[dict]:
        directory = Path(trace_dir)
        store = CheckpointStore(directory / "atlas_run.sqlite3")
        terminal = {
            item["key"]
            for item in store.items("datalinks")
            if item["status"] in self.TERMINAL_DATALINK_STATUSES
        }
        publications = []
        identities = set()
        for page in store.items("search_pages"):
            if self._cancelled():
                break
            if page["status"] != "available":
                continue
            for publication in (page.get("payload") or {}).get("publications", []):
                if self._cancelled():
                    break
                key = self.publication_checkpoint_key(publication)
                identity = self.publication_identity(publication)
                if key not in terminal or identity in identities:
                    continue
                identities.add(identity)
                publications.append(publication)
        return publications

    @staticmethod
    def publication_checkpoint_key(publication: dict) -> str:
        return (
            f"{str(publication.get('source') or '')}:"
            f"{str(publication.get('epmc_id') or '')}"
        )

    @staticmethod
    def publication_identity(publication: dict) -> tuple[str, str, str]:
        return (
            str(publication.get("source") or ""),
            str(publication.get("epmc_id") or ""),
            str(publication.get("pmid") or ""),
        )


@contextmanager
def stage_worker_activity_lock(trace_dir: str | Path, stage: str):
    """Permit at most one worker for a run/stage pair."""

    directory = Path(trace_dir)
    lock_directory = directory.parent / ".stage-worker-locks"
    lock_directory.mkdir(parents=True, exist_ok=True)
    lock_name = hashlib.sha256(f"{directory.name}\0{stage}".encode()).hexdigest()
    lock_path = lock_directory / f"{lock_name}.lock"
    with open(lock_path, "a+b") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise StageWorkerBusy(
                f"{stage} worker is already active for run {directory.name}"
            ) from error
        try:
            yield lock_path
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def stage_worker_locks(trace_dir: str | Path, stage: str):
    """Acquire shared workflow and per-run/stage ownership without blocking."""

    directory = Path(trace_dir)
    with ExitStack() as stack:
        try:
            from ThematicAtlases.runtime.contracts import prepare_block_format
            prepare_block_format(directory)
            stack.enter_context(
                workflow_activity_lock(
                    directory.parent,
                    exclusive=False,
                    blocking=False,
                )
            )
            stack.enter_context(stage_worker_activity_lock(directory, stage))
        except StageWorkerBusy:
            raise
        except RuntimeError as error:
            raise StageWorkerBusy(str(error)) from error
        yield
