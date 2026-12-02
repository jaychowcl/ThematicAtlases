from __future__ import annotations

from ThematicAtlases.stages.metadata import MetadataStage, MetadataRequest

import json
import logging
from typing import Any

from ThematicAtlases.wrappers.epmc import EuropePMCWrapper
from ThematicAtlases.wrappers.ae import ArrayExpressWrapper
from ThematicAtlases.wrappers.geo import GEOWrapper
from ThematicAtlases.collector.resume import (
    TraceMetadataResumer,
    configure_default_collector_factory,
)
from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry
from ThematicAtlases.pipeline import AtlasStagePause, DISCOVERY_STOP_STAGES

logger = logging.getLogger(__name__)


class AtlasCollector:
    def __init__(
        self,
        epmc_wrapper_factory=None,
        metadata_handlers: dict | None = None,
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
        metadata_resume_orchestrator_factory=None,
        capability_registry: RepositoryCapabilityRegistry | None = None,
    ):
        self._epmc_wrapper_factory = epmc_wrapper_factory or EuropePMCWrapper
        self._metadata_handlers = (
            {
                "arrayexpress": ArrayExpressWrapper,
                "geo": GEOWrapper,
            }
            if metadata_handlers is None
            else metadata_handlers
        )
        self._capability_registry = (
            capability_registry or RepositoryCapabilityRegistry()
        )
        self._metadata_repositories = self._normalized_metadata_repositories(
            metadata_repositories
        )
        self._metadata_resume_orchestrator_factory = metadata_resume_orchestrator_factory
        self._metadata_resume_orchestrator_instance = None
        self.provider_attempts = 0
        self.retry_count = 0
        self.rate_wait_seconds = 0.0

    def resume_metadata(
        self,
        trace_dir: str,
        *,
        audit_enrichment_only: bool = False,
        retry_tags=None,
    ) -> dict:
        """Collect metadata for the current datalink snapshot in a trace."""
        return self._metadata_resume_orchestrator().resume(
            trace_dir,
            audit_enrichment_only=audit_enrichment_only,
            retry_tags=retry_tags,
        )

    def _metadata_resume_orchestrator(self):
        if self._metadata_resume_orchestrator_instance is not None:
            return self._metadata_resume_orchestrator_instance
        if self._metadata_resume_orchestrator_factory is not None:
            instance = self._metadata_resume_orchestrator_factory()
        else:
            instance = TraceMetadataResumer(collector_factory=lambda: self)
        self._metadata_resume_orchestrator_instance = instance
        return instance

    def collect_jsons(
        self,
        query: list[str] | None = None,
        file: str | None = None,
        out: str | None = None,
        metadata_repositories: list[str] | None = None,
        max_publications: int | None = None,
        max_publications_per_query: list[int | None] | None = None,
        collect_metadata: bool = True,
        checkpoint_store=None,
        scrape_fulltext_accessions: bool = True,
        stop_after: str | None = None,
    ) -> list[dict]:
        selected_repositories = self._selected_metadata_repositories(
            metadata_repositories=metadata_repositories
        )
        logger.info("Atlas collect_jsons progress stage=query-loading")
        queries = list(query or [])

        if file is not None:
            queries.extend(self._load_queries(file))

        logger.info("Atlas collect_jsons stats query_count=%s", len(queries))
        logger.info("Atlas collect_jsons progress stage=collect-accessions")
        accession_options = {
            "queries": queries,
            "max_publications": max_publications,
            "scrape_fulltext_accessions": scrape_fulltext_accessions,
        }
        if stop_after in DISCOVERY_STOP_STAGES:
            accession_options["stop_after"] = stop_after
        if max_publications_per_query is not None:
            accession_options["max_publications_per_query"] = (
                max_publications_per_query
            )
        if checkpoint_store is not None:
            accession_options["checkpoint_store"] = checkpoint_store
        from ThematicAtlases.runtime import review_metadata
        if review_metadata.required(checkpoint_store):
            checkpoint_store.replace_review_study_links({})
        accessions = self._epmc_wrapper().collect_accessions(**accession_options)
        logger.info(
            "Atlas collect_jsons progress stage=collect-accessions-complete raw_accessions=%s",
            len(accessions),
        )
        logger.info("Atlas collect_jsons progress stage=filter-accessions")
        result = self.filter_accessions(
            accessions,
            metadata_repositories=selected_repositories,
        )
        review_metadata.record_links(checkpoint_store, result, self, selected_repositories)
        if collect_metadata:
            from ThematicAtlases.workflows.collection_overlap import current
            overlap = current(checkpoint_store)
            if overlap is not None:
                overlap.finish_discovery()
            self._set_pipeline_stage(checkpoint_store, "metadata", "running")
            if overlap is not None:
                overlap.start_review(result)
            logger.info("Atlas collect_jsons progress stage=collect-accession-metadata")
            result = self.collect_accession_metadata(
                jsons=result,
                metadata_repositories=selected_repositories,
                checkpoint_store=checkpoint_store,
            )
            logger.info(
                "Atlas collect_jsons progress stage=collect-accession-metadata-complete metadata_records=%s",
                len(result),
            )
            self._set_pipeline_stage(checkpoint_store, "metadata", "complete")
            if stop_after == "metadata":
                from ThematicAtlases.runtime.conversion_records import materialized_records
                raise AtlasStagePause(
                    "metadata",
                    {"accessions": materialized_records(result), "publication_texts": {}},
                )
        else:
            logger.info("Atlas collect_jsons progress stage=skip-accession-metadata")

        if out is not None:
            logger.info("Atlas collect_jsons progress stage=write-output output_path=%s", out)
            with open(out, "w", encoding="utf-8") as handle:
                json.dump(result, handle, indent=2)

        logger.info(
            "Atlas collect_jsons stats query_count=%s raw_accessions=%s metadata_records=%s collect_metadata=%s output_path=%s",
            len(queries),
            len(accessions),
            len(result),
            collect_metadata,
            out,
        )
        return result

    @staticmethod
    def _set_pipeline_stage(checkpoint_store, stage: str, state: str) -> None:
        if checkpoint_store is not None:
            checkpoint_store.set_meta(
                "pipeline_position",
                {"stage": stage, "state": state, "contract_version": "1.0"},
            )

    def _load_queries(self, file: str) -> list[str]:
        with open(file, encoding="utf-8") as handle:
            return [
                line.strip()
                for line in handle
                if line.strip() and not line.strip().startswith("#")
            ]

    def filter_accessions(
        self,
        accessions: list[dict],
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> list[dict]:
        selected_repositories = self._selected_metadata_repositories(
            metadata_repositories=metadata_repositories
        )
        filtered_accessions = []
        for record in accessions:
            if self.is_handled_accession(
                record=record,
                metadata_repositories=selected_repositories,
            ):
                filtered_accessions.append(record)
                continue
            repository = self.unsupported_metadata_repository(record)
            if repository is not None:
                filtered_accessions.append(self._unsupported_record(record, repository))
        logger.info(
            "Atlas accession filter stats input_accessions=%s output_accessions=%s dropped_accessions=%s",
            len(accessions),
            len(filtered_accessions),
            len(accessions) - len(filtered_accessions),
        )
        return filtered_accessions

    def is_handled_accession(
        self,
        record: dict,
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> bool:
        return (
            self.metadata_repository(
                record=record,
                metadata_repositories=metadata_repositories,
            )
            is not None
        )

    def collect_accession_metadata(
        self,
        jsons: list[dict],
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
        checkpoint_store=None,
        retry_tags=None,
    ) -> list[dict]:
        if retry_tags is not None:
            raise ValueError("Identifier retry tags are retired; retry metadata_conversion for the whole study")
        from ThematicAtlases.runtime.study_crossrefs import project_records
        selected = self._selected_metadata_repositories(metadata_repositories)
        return MetadataStage(self).run(MetadataRequest(
            jsons=project_records(jsons,checkpoint_store,selected),
            metadata_repositories=metadata_repositories,
            checkpoint_store=checkpoint_store,
            retry_tags=retry_tags,
        )).records

    def available_accession_metadata(
        self,
        jsons: list[dict],
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
        checkpoint_store=None,
    ) -> list[dict]:
        """Overlay completed repository metadata without performing downloads."""
        selected = self._selected_metadata_repositories(metadata_repositories)
        from ThematicAtlases.runtime.study_crossrefs import project_records
        records = []
        grouped = {}
        for ordinal, original_record in enumerate(project_records(jsons,checkpoint_store,selected)):
            record = {**original_record, "_atlas_discovery_ordinal": ordinal}
            if str(record.get("metadata_status") or "").lower() == "unsupported":
                records.append(record)
                continue
            repository = self.metadata_repository(record, selected)
            if repository is not None:
                grouped.setdefault(repository, []).append(record)
        for repository, repository_records in grouped.items():
            handler = self.metadata_handler(repository)
            if checkpoint_store is not None and hasattr(handler, "available_accession_metadata"):
                records.extend(
                    handler.available_accession_metadata(repository_records, checkpoint_store)
                )
            else:
                records.extend(repository_records)
        return self._deduplicate_repository_aliases(records)

    def _deduplicate_repository_aliases(self, records: list[dict]) -> list[dict]:
        """Reconcile connected verified identities, retaining payload alternatives."""
        ordered = sorted(
            records,
            key=lambda record: int(record.get("_atlas_discovery_ordinal", len(records))),
        )
        result: dict[int, dict] = {}
        alias_owners: dict[str, int] = {}
        for record_index, record in enumerate(ordered):
            aliases = self._metadata_aliases(record)
            owner_indexes = {
                alias_owners[alias] for alias in aliases if alias in alias_owners
            }
            if owner_indexes:
                owner_index = min(owner_indexes)
                for other in sorted(owner_indexes - {owner_index}):
                    result[owner_index] = self._merge_alias_record(result[owner_index], result.pop(other))
                    for alias, owner in list(alias_owners.items()):
                        if owner == other:
                            alias_owners[alias] = owner_index
                result[owner_index] = self._merge_alias_record(result[owner_index], record)
                for alias in aliases | self._metadata_aliases(result[owner_index]):
                    alias_owners[alias] = owner_index
                continue
            owner_index = record_index
            result[owner_index] = record
            for alias in aliases:
                alias_owners[alias] = owner_index
        return [
            {key: value for key, value in record.items() if key != "_atlas_discovery_ordinal"}
            for record in result.values()
        ]

    @staticmethod
    def _metadata_aliases(record: dict) -> set[str]:
        aliases = {str(record.get("datalink_id") or "").strip().upper()}
        aliases.update(record.get('verified_accession_aliases') or [])
        package = record.get("accession_metadata")
        series = package.get("series") if isinstance(package, dict) else None
        accessions = series.get("accession") if isinstance(series, dict) else None
        for accession in accessions if isinstance(accessions, list) else [accessions]:
            value = accession.get("value") if isinstance(accession, dict) else accession
            if value not in (None, ""):
                aliases.add(str(value).strip().upper())
        aliases.discard("")
        return aliases

    @staticmethod
    def _merge_alias_record(first: dict, later: dict) -> dict:
        from ThematicAtlases.wrappers.metadata_records import merge_metadata_evidence
        merged = merge_metadata_evidence(first, later)
        if first.get('datalink_id') != later.get('datalink_id'):
            # Capability belongs to the retained canonical accession, while
            # metadata_repository and conversion evidence belong to the winner.
            try:
                merged['accession_repository'] = RepositoryCapabilityRegistry().for_accession(first['datalink_id']).repository_id
            except ValueError:
                merged.pop('accession_repository', None)
        merged['verified_accession_aliases'] = sorted(AtlasCollector._metadata_aliases(first) | AtlasCollector._metadata_aliases(later))
        publications = []
        for publication in [
            *(first.get("publications") or []),
            *(later.get("publications") or []),
        ]:
            if publication not in publications:
                publications.append(publication)
        if publications:
            merged["publications"] = publications
        datalinks = []
        for record in (first, later):
            candidates = [
                *(record.get("original_datalinks") or []),
                {
                    "datalink_id": record.get("datalink_id", ""),
                    "datalink_id_scheme": record.get("datalink_id_scheme", ""),
                    "datalink_url": record.get("datalink_url", ""),
                    "datalink_category": record.get("datalink_category", ""),
                },
            ]
            for candidate in candidates:
                if candidate not in datalinks:
                    datalinks.append(candidate)
        merged["original_datalinks"] = datalinks
        return merged

    def metadata_repository(
        self,
        record: dict,
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None = None,
    ) -> str | None:
        selected_repositories = self._selected_metadata_repositories(
            metadata_repositories=metadata_repositories
        )

        accession = record.get("datalink_id")
        for repository in selected_repositories:
            if self._handler_status(repository) != "supported":
                continue
            capability = self._capability_registry.require(repository)
            if capability.matches(accession):
                return repository

        return None

    def unsupported_metadata_repository(self, record: dict) -> str | None:
        repository = str(record.get("accession_repository") or "").strip().lower()
        if not repository or self._handler_status(repository) == "supported":
            return None
        return repository

    @staticmethod
    def _unsupported_record(record: dict, repository: str) -> dict:
        return {
            **record,
            "metadata_repository": repository,
            "metadata_status": "unsupported",
            "accession_metadata": None,
        }

    def _handler_status(self, repository: str) -> str:
        handler_factory = self._metadata_handlers.get(repository)
        if handler_factory is None:
            return "unsupported"
        return str(
            getattr(handler_factory, "metadata_handler_status", "supported")
        ).lower()

    def _is_geo_accession(self, record: dict) -> bool:
        return self._capability_registry.require("geo").matches(
            record.get("datalink_id")
        )

    def _is_arrayexpress_accession(self, record: dict) -> bool:
        return self._capability_registry.require("arrayexpress").matches(
            record.get("datalink_id")
        )

    def metadata_handler(self, repository: str) -> Any:
        """Instantiate the selected repository metadata handler or fail closed."""
        handler_factory = self._metadata_handlers.get(repository)

        if handler_factory is not None:
            return handler_factory()

        raise ValueError(f"Unsupported metadata repository: {repository}")

    def _accumulate_request_metrics(self, handler: Any) -> None:
        metric_names = ("provider_attempts", "retry_count", "rate_wait_seconds")
        metrics = (
            handler
            if all(hasattr(handler, name) for name in metric_names)
            else getattr(handler, "_request_policy", handler)
        )
        if not all(
            hasattr(metrics, name)
            for name in metric_names
        ):
            return
        self.provider_attempts += int(metrics.provider_attempts)
        self.retry_count += int(metrics.retry_count)
        self.rate_wait_seconds += float(metrics.rate_wait_seconds)

    def _epmc_wrapper(self):
        return self._epmc_wrapper_factory()

    def _selected_metadata_repositories(
        self,
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None,
    ) -> tuple[str, ...]:
        if metadata_repositories is None:
            return self._metadata_repositories

        return self._normalized_metadata_repositories(metadata_repositories)

    def _normalized_metadata_repositories(
        self,
        metadata_repositories: list[str] | tuple[str, ...] | set[str] | None,
    ) -> tuple[str, ...]:
        if metadata_repositories is None:
            metadata_repositories = self._capability_registry.repository_ids

        normalized = tuple(
            dict.fromkeys(str(repository).strip().lower() for repository in metadata_repositories)
        )
        unsupported = sorted(
            repository
            for repository in normalized
            if repository not in self._capability_registry.capabilities
        )

        if unsupported:
            raise ValueError(
                "Unsupported metadata repositories: "
                f"{', '.join(unsupported)}. "
                "Expected one or more of: "
                f"{', '.join(sorted(self._capability_registry.repository_ids))}."
            )

        return normalized


configure_default_collector_factory(AtlasCollector)
