# codebase.md Index

- [Small myositis reference benchmark](myositis-case-study.md): native TA atlas,
  fewer than 50 review targets, cache-only ontology policy, independent reference
  [assessments and collection outcomes](myositis-case-study.md#reference-baseline),
  [review coverage and unresolved outcomes](myositis-case-study.md#review-results),
  [harmonization outcomes](myositis-case-study.md#harmonization-results),
  [stage/provider/model measurements](myositis-case-study.md#resource-use),
  [offline validation and artifacts](myositis-case-study.md#validation).
  [Atlas 1.2 reliability follow-up](myositis-case-study.md#reliability-follow-up),
  [43-item resolution checklist](myositis-case-study.md#resolution-checklist),
  [follow-up validation](myositis-case-study.md#reliability-validation),
  [repair and preparation profiles](myositis-case-study.md#reliability-measurements),
  and [new baseline paused at 6,460 rows](myositis-case-study.md#reliability-live-run)
  cover sample-row gates, unstarted evaluation, runtime/cache identity, model
  allowances, diagnostics and profiling.

Stable anchors route into `docs/codebase.md`. Read this file first, choose the
relevant section id or keyword, then retrieve only that anchored section.

```bash
$HOME/.codex/retrieve_codebase_section.py --id <section-id>
```

Use `--query <keyword>` when the id is unknown.

## Current workflow contract

- id: workflow-checkpoints-v2
  title: [Completed-work checkpoint contract 2.1](codebase.md#workflow-checkpoints-v2)
  anchor: workflow-checkpoints-v2
  recovery: Structured MSC provider_issue reasons, verified ENA fallback, terminal BioStudies access denial, valid partial output, automatic partial-study resume, verified checkpoint import reuse, cooldowns, latest-attempt selection and manual recovery.
  purpose: Sample species screening, targeted ENA file-report recovery, trace-bound converter compatibility, combined text/extraction, read-only SQLite reconstruction, partial retries, trace admission and worker roots.
  keywords: Converter.convert, metadata_conversion, checkpoint_blocks, checkpoint_streams, immutable attempts, checkpoint-backed collection, package identity, bounded collector memory, 4 MiB, ordered diagnostic references, debug_snapshots, pre-filter review snapshots, export-review-snapshot, publication_text, text_ref, pipeline_position, partial metadata, required_sample_taxon, species_screen, ENA file report, migration required, forks, benchmarks, golden fixtures, stale review inputs, active queries, pagination caps, canonical fingerprints, activity lock, terminal worker eligibility, degraded retry

## Canonical architecture routes

- id: architecture
  title: [Architecture](codebase.md#architecture)
  anchor: architecture
  purpose: High-level purpose, runtime topology, subsystem ownership, and whole-codebase navigation.
  keywords: architecture, Atlas, CLI, collector, filterer, harmonizer, checkpoint, benchmark

- id: system-context-and-boundaries
  title: [System Context And Boundaries](codebase.md#system-context-and-boundaries)
  anchor: system-context-and-boundaries
  purpose: External actors, delegated packages, persistence, network, trust, privacy, and failure ownership.
  keywords: Europe PMC, NCBI, ENA, BioStudies, Google ADC, agentic-curator 6.x, meta-standards-converter 9.x, MSC MINiML 3.0/3.1, Atlas document schema 1.0/1.1/1.2, H5AD metadata schema 1.0, SQLite schema 2, privacy, safe errors

- id: architectural-decisions
  title: [Architectural Decisions](codebase.md#architectural-decisions)
  anchor: architectural-decisions
  purpose: Evidence-safe documented and observed design choices, consequences, and affected components.
  keywords: AD-001, AD-002, AD-003, AD-004, AD-005, AD-006, Atlas v1, observed, documented, decisions

- id: design-invariants-and-expectations
  title: [Design Invariants And Expectations](codebase.md#design-invariants-and-expectations)
  anchor: design-invariants-and-expectations
  purpose: Atlas v1 validation, state authority, transaction, compatibility, retry, archive, logging, and privacy rules future changes must preserve.
  keywords: AtlasDocument, schema_version, atlas_run.sqlite3, run ID, UTC, entropy, rollback, fingerprint, retryable, archive

- id: component-relationships-and-data-flow
  title: [Component Relationships And Data Flow](codebase.md#component-relationships-and-data-flow)
  anchor: component-relationships-and-data-flow
  purpose: Directional contracts, lifecycle ownership, exchanged data, and failure propagation between components.
  keywords: AtlasCollector, AtlasFilterer, PublicationTextReviewer, AtlasHarmonizer, CheckpointStore, data flow

- id: entrypoints-and-interfaces
  title: [Entrypoints And Interfaces](codebase.md#entrypoints-and-interfaces)
  anchor: entrypoints-and-interfaces
  purpose: Installed CLI, Python imports, focused scripts, supported inputs, and emitted artifacts.
  keywords: thematic-atlas, collect-datasets, create-atlas, harmonize-datasets, resume, run scripts

- id: orchestrators-and-core-types
  title: [Orchestrators And Core Types](codebase.md#orchestrators-and-core-types)
  anchor: orchestrators-and-core-types
  purpose: Responsibilities, dependencies, state ownership, and failure behavior of the main implementation types.
  keywords: Atlas, AtlasCollector, AtlasFilterer, AtlasHarmonizer, CheckpointStore, DevTraceWriter

- id: public-api-reference
  title: [Public API Reference](codebase.md#public-api-reference)
  anchor: public-api-reference
  purpose: Exhaustive exported symbols, supported workflow methods, signatures, outputs, failures, side effects, and sources.
  keywords: exports, __all__, methods, signatures, wrappers, benchmark_ThematicAtlases, CheckpointStore

- id: principal-workflows
  title: [Principal Workflows](codebase.md#principal-workflows)
  anchor: principal-workflows
  purpose: Branch-complete diagrams, stages, pseudocode, and call labels for the eight supported workflows plus the archived-runner tombstone.
  keywords: collection, creation, harmonization, resume, retry, amendment, archive, review, metadata repair, benchmark

- id: extension-and-change-guidance
  title: [Extension And Change Guidance](codebase.md#extension-and-change-guidance)
  anchor: extension-and-change-guidance
  purpose: Supported extension patterns, compatibility impact, tests, docs, and coupling to avoid.
  keywords: extension points, repository adapter, CLI option, checkpoint stage, provider, schema, tests

## Individual interface, decision, type, and workflow routes

- id: repository-capabilities-v1
  title: [Repository capability contract 1.0](codebase.md#repository-capabilities-v1)
  anchor: repository-capabilities-v1
  purpose: Canonical immutable GEO/ArrayExpress grammar, review identity, adapter/provider, harmonization, and end-to-end capability rules.
  keywords: RepositoryCapabilityRegistry, GEO, ArrayExpress, accession grammar, review identity, harmonization support, capability contract 1.0

- id: runtime-contracts-v2
  title: [Runtime status and safe-error contracts](codebase.md#runtime-contracts-v2)
  anchor: runtime-contracts-v2
  purpose: Authoritative status 2.0 axes and persistence-safe error envelope semantics.
  keywords: OperationStatusV2, execution, completeness, evidence confidence, validation, publication disposition, SafeErrorEnvelope, correlation ID

- id: request-policy
  title: [Typed resource and request policy](codebase.md#request-policy)
  anchor: request-policy
  purpose: Standard/large ceilings, explicit overrides, HTTPS/redirect/decoded-response/aggregate boundaries, cross-process host pacing and cooldowns, retry control, worker limits, and delegated disk preflight.
  keywords: ResourceProfile, standard, large, resource override, RequestPolicy, HostRequestGate, flock, Retry-After, cooldown, full jitter, provider attempts, rate wait, HTTPS, redirects, compressed response, max_xml_bytes, aggregate download

- id: interface-thematic-atlas-cli
  title: [Installed thematic-atlas CLI](codebase.md#interface-thematic-atlas-cli)
  anchor: interface-thematic-atlas-cli
  purpose: Installed command registration, subcommands, theme-first creation defaults, eight staged pauses on create/resume, option forwarding, outputs, and failures.
  keywords: thematic-atlas, collect-datasets, create-atlas, theme, query generation, thematic review, harmonize-datasets, resume, fork-run, worker-snapshot, export-review-snapshot, stop-after, query-results, datalinks, accession-graph, metadata, review, harmonization, SIGINT, SIGTERM, exit 2, argparse

- id: interface-python-atlas
  title: [Python Atlas interface](codebase.md#interface-python-atlas)
  anchor: interface-python-atlas
  purpose: Supported Python import, workflow methods, and specialist package exports.
  keywords: Python, Atlas, import, workflow API, public symbols

- id: interface-focused-runners
  title: [Archived focused runner interfaces](codebase.md#interface-focused-runners)
  anchor: interface-focused-runners
  purpose: Tombstone for removed repository-root runners and route to the canonical GSK adapter workflow.
  keywords: archived, fibrosis, canonical GSK, adapter, local recovery

- id: decision-checkpointed-traces
  title: [Checkpointed trace decision](codebase.md#decision-checkpointed-traces)
  anchor: decision-checkpointed-traces
  purpose: Observed decision to combine readable artifacts with fingerprinted item checkpoints.
  keywords: AD-002, SQLite, checkpoints, fingerprints, retry, trace

- id: decision-shared-publication-texts
  title: [Shared publication text decision](codebase.md#decision-shared-publication-texts)
  anchor: decision-shared-publication-texts
  purpose: Observed normalization of publication text into one referenced shared map.
  keywords: AD-003, publication_texts, publication_text_ref, deduplication

- id: decision-delegated-model-work
  title: [Delegated stage and model work decision](codebase.md#decision-delegated-model-work)
  anchor: decision-delegated-model-work
  purpose: Observed root-orchestrator delegation to stage components and external model packages.
  keywords: AD-001, Atlas, delegation, agentic-curator, components

- id: decision-safe-run-archival
  title: [Verified run archival decision](codebase.md#decision-safe-run-archival)
  anchor: decision-safe-run-archival
  purpose: Observed lock, SQLite checkpoint, stable-snapshot, verification, and atomic-publication rules for whole-run archives.
  keywords: AD-005, archive, activity lock, WAL, SHM, snapshot, checksum, atomic, fsync, ArchiveDurabilityError, symlink

- id: decision-central-atlas-document
  title: [Central Atlas document and run authority](codebase.md#decision-central-atlas-document)
  anchor: decision-central-atlas-document
  purpose: Observed Atlas v1 public-boundary, normalized lifecycle authority, and fail-closed compatibility decision.
  keywords: AD-006, AtlasDocument, AtlasDocumentAdapter, atlas_run.sqlite3, single database, v1, legacy unversioned

- id: type-atlas
  title: [Atlas orchestrator](codebase.md#type-atlas)
  anchor: type-atlas
  purpose: Root workflow ownership and delegation to injected stage and run-lifecycle collaborators.
  keywords: Atlas, create_atlas, collect_datasets, resume, harmonize, AtlasRunLifecycle, dependency injection

- id: type-atlas-run-lifecycle
  title: [AtlasRunLifecycle](codebase.md#type-atlas-run-lifecycle)
  anchor: type-atlas-run-lifecycle
  purpose: Run identity, status aggregation, public exact resume selection, checkpoint-contract reconciliation, archival, and resumed publication.
  keywords: AtlasRunLifecycle, resolve_resume_run_directory, run ID, resume directory, checkpoint contract, publication, archive

- id: type-atlas-document
  title: [AtlasDocument v1](codebase.md#type-atlas-document)
  anchor: type-atlas-document
  purpose: Versioned domain dataclasses, owner-produced golden fixture, strict validation, deterministic JSON, cross-reference invariants, and preservation of MSC-owned MINiML package metadata.
  keywords: AtlasDocument, schema_version, miniml_schema_version, MINiMLPackage, metadata, golden fixture, downstream contract, dataclass, codec, validation, atomic JSON

- id: type-atlas-document-service
  title: [AtlasDocumentService](codebase.md#type-atlas-document-service)
  anchor: type-atlas-document-service
  purpose: Application use case for Atlas v1 assembly, internal projection, summary derivation, and publication.
  keywords: AtlasDocumentService, application, assemble, to_legacy, summary, publish

- id: type-atlas-ports
  title: [Atlas application ports](codebase.md#type-atlas-ports)
  anchor: type-atlas-ports
  purpose: Runtime-checkable collaborator protocols and dependency direction for extensible application composition.
  keywords: CollectorPort, FiltererPort, HarmonizerPort, ArtifactPublisherPort, Protocol, dependency injection

- id: type-atlas-document-adapter
  title: [AtlasDocumentAdapter](codebase.md#type-atlas-document-adapter)
  anchor: type-atlas-document-adapter
  purpose: Internal anti-corruption boundary for strict Atlas v1 projection, lossless MINiML metadata transport, evidence envelopes, and provider harmonization targets.
  keywords: AtlasDocumentAdapter, assemble, to_legacy, accessions, MSC MINiML 3.0/3.1, canonical JSON, strict validation, publication_texts, hz fields, harmonization patch, source_provenance, source_pointer_map, unresolved targets, ontology_lookup, v1 projection

- id: type-atlas-run-store
  title: [AtlasRunStore](codebase.md#type-atlas-run-store)
  anchor: type-atlas-run-store
  purpose: Versioned normalized Atlas v1 run, stage, work, attempt, metadata, artifact, and event persistence.
  keywords: AtlasRunStore, atlas_run.sqlite3, schema version 2, work_items, attempts, run_metadata, triggers, artifacts, events

- id: type-json-artifact-bundle-publisher
  title: [JsonArtifactBundlePublisher](codebase.md#type-json-artifact-bundle-publisher)
  anchor: type-json-artifact-bundle-publisher
  purpose: Crash-durable immutable JSON generations, atomic current pointer, compatibility views, recovery, and resolution.
  keywords: JsonArtifactBundlePublisher, generation, current.json, fsync, manifest, compatibility, recovery, atomic

- id: type-atlas-collector
  title: [AtlasCollector](codebase.md#type-atlas-collector)
  anchor: type-atlas-collector
  purpose: Three-source accession discovery, repository routing, metadata collection, and metadata-resume ownership.
  keywords: AtlasCollector, TraceMetadataResumer, Europe PMC, PubMed GDS, link graph, GEO, ArrayExpress

- id: type-publication-text-reviewer
  title: [Publication text review types](codebase.md#type-publication-text-reviewer)
  anchor: type-publication-text-reviewer
  purpose: Text mapping, generic theme-derived review dispatch, filtering, trace persistence, and bounded concurrent independent-review ownership.
  keywords: AtlasFilterer, PublicationTextReviewer, TracePublicationReviewResumer, snapshot_accessions, publication_keys, facade forwarding, resolved metadata gate, main_pipeline_phase, publication_limit, review_action_limit, cancelled, model cooldown, provider attempts, item deadline, bounded lock, incremental_review_progress, checkpoint reuse, stable criteria catalogue, evidence contract 2, contract version 9

- id: type-atlas-harmonizer
  title: [AtlasHarmonizer](codebase.md#type-atlas-harmonizer)
  anchor: type-atlas-harmonizer
  purpose: Eligible metadata selection, work caching, provider delegation, and fallback behavior.
  keywords: AtlasHarmonizer, ontology, work key, execution identity, model, prompt digest, embedding, ontology source, checkpoint invalidation, degraded, details

- id: type-checkpoint-store
  title: [CheckpointStore](codebase.md#type-checkpoint-store)
  anchor: type-checkpoint-store
  purpose: SQLite schema, fingerprints, item history, retry selection, discovery checkpoints, comparison archives, deterministic cross-process item locks, and stage summaries; provider pacing is delegated to the host gate.
  keywords: CheckpointStore, SQLite, pubmed_gds_links, gds_summaries, request_retries, atomic batch, status index, history index, item lock, item_locks, bounded wait, HostRequestGate

- id: type-trace-stage-worker
  title: [TraceStageWorker](codebase.md#type-trace-stage-worker)
  anchor: type-trace-stage-worker
  purpose: Four one-shot text/scrape, PubMed-GDS graph, metadata, and review frontiers sharing canonical checkpoints with the main process.
  keywords: TraceStageWorker, StageWorkerBusy, worker snapshot, text, graph, metadata, review, actionable frontier, due retry, cooldown deferred, public MSC metrics, provider attempts, rate wait, cooperative cancellation, pre-claim frontier cancellation, singleton lock, item limit, yield

- id: type-europe-pmc-wrapper
  title: [EuropePMCWrapper](codebase.md#type-europe-pmc-wrapper)
  anchor: type-europe-pmc-wrapper
  purpose: Europe PMC network boundary and composition point for Datalinks, publication-text scanning, and injected official PubMed-GDS graph discovery.
  keywords: EuropePMCWrapper, PubMedGDSLinkGraphWrapper, PublicationRecordPolicy, search, datalinks, fullTextXML, isOpenAccess, batch eligibility, ncbiBioC, coverage gap, terminal unavailable, ELink, ESummary, pubmed_gds, HostRequestGate, Retry-After, NCBI tool, NCBI email, API key, main_pipeline_phase, publication text lock

- id: type-geo-wrapper
  title: [GEOWrapper](codebase.md#type-geo-wrapper)
  anchor: type-geo-wrapper
  purpose: GEO network/enrichment boundary with injected canonical package projection and deterministic GSE record policy.
  keywords: GEOWrapper, GEORecordPolicy, NCBI, GEO, MINiML, HostRequestGate, NCBI_API_KEY, tool, email, projection, deduplication, SRA, ENA

- id: type-fibrosis-meta-pubs-recall-benchmark
  title: [Fibrosis meta-publication recall benchmark](codebase.md#type-fibrosis-meta-pubs-recall-benchmark)
  anchor: type-fibrosis-meta-pubs-recall-benchmark
  purpose: Direct offline reviewed-trace/TSV runner with aggregate and per-reference-set exact DOI/PMID recall across the combined fibrosis references.
  keywords: benchmark_fibrosis_meta_pubs_recall, TSV, trace, DOI, PMID, aggregate, recall, Leonie, Taylor, He, Jaimes Campos, ILD

- id: type-fibrosis-meta-pubs-query-recall-benchmark
  title: [Fibrosis publication query-recall benchmark](codebase.md#type-fibrosis-meta-pubs-query-recall-benchmark)
  anchor: type-fibrosis-meta-pubs-query-recall-benchmark
  purpose: Read-only trace SQLite benchmark of exact reference recall in raw Europe PMC search pages before accession discovery or review, including lower-bound partial reports.
  keywords: benchmark_fibrosis_meta_pubs_query_recall, atlas_run.sqlite3, search_pages, search_queries, resolved_queries, query recall, partial, lower bound, read only

- id: type-fibrosis-meta-pubs-review-benchmark
  title: [Fibrosis meta-publication review benchmark](codebase.md#type-fibrosis-meta-pubs-review-benchmark)
  anchor: type-fibrosis-meta-pubs-review-benchmark
  purpose: Trace-free reviewer positive control with resumable raw provider SQLite, pre-validation GEO/ArrayExpress evidence, source-compatible duplicate sample-title warnings, targeted terminal-metadata retry, compact derived CSV, privacy-safe diagnostics audit, default complete-context gating, opt-in text-only review, production TA review, and context-stratified three-class scoring over 90 all-relevant identities.
  keywords: benchmark_fibrosis_meta_pubs_review, raw cache, SQLite, CheckpointStore, hydrate-only, retry-terminal-metadata, include-text-only, context tier, full_context, text_only, schema 1.1, miniml-3.0-source-compat-v1, duplicate sample title, unique iid, accepted warning, xsd_uniqueness, gzip, checksum, MINiML XML, IDF, SDRF, pre-canonical, validation diagnostics, abstractText, cache audit, terminal negative, partial enrichment, CSV, 90 publications, all relevant, Europe PMC, enriched MINiML, PubMed, SRA, ENA, complete metadata gate, metadata_incomplete, relevant recall, confusion matrix, macro F1

- id: workflow-collection
  title: [Collection workflow](codebase.md#workflow-collection)
  anchor: workflow-collection
  purpose: Query validation and resolution through discovery, metadata routing, text mapping, review, provenance, and atlas output.
  keywords: collection, query, resolved_queries, provenance, datalink, full text, unsupported accessions, metadata handler status, review, empty result

- id: workflow-atlas-creation
  title: [Atlas creation workflow](codebase.md#workflow-atlas-creation)
  anchor: workflow-atlas-creation
  purpose: Theme-first query generation/review, eight durable pause boundaries, collection, harmonization, Atlas v1 assembly, rollback-safe bundle publication, normalized tracing, and outputs.
  keywords: create_atlas, required theme, generated queries, thematic_review, stop_after, query-results, datalinks, publication-text, fulltext-accessions, accession-graph, metadata, review, harmonization, AtlasDocumentAdapter, JsonArtifactBundlePublisher, unsupported inventory, atlas_run.sqlite3, pause summary, run_paused, rollback, trace

- id: workflow-harmonization
  title: [Harmonization workflow](codebase.md#workflow-harmonization)
  anchor: workflow-harmonization
  purpose: Eligible work selection, memoization, adapter controls, checkpoint replay, ontology calls, fallback, and details.
  keywords: harmonization, work key, execution identity, model, prompt digest, embedding, ontology source, checkpoint invalidation, controls, terminal, retryable, status 2.0, not_run, degraded, failed, safe error

- id: workflow-resume-and-retry
  title: [Resume and retry workflow](codebase.md#workflow-resume-and-retry)
  anchor: workflow-resume-and-retry
  purpose: Trace selection, fingerprint validation, selective requeue, pre-graph discovery migration, reuse, and continuation.
  keywords: resume, retry-stage, retry-item, degraded, metadata pause, fork-run, migrate_discovery_run, PubMed GDS, CheckpointStore

- id: workflow-query-amendment-and-archive
  title: [Query amendment and archive workflow](codebase.md#workflow-query-amendment-and-archive)
  anchor: workflow-query-amendment-and-archive
  purpose: Safe query-fingerprint replacement and stable durable-snapshot whole-run relocation.
  keywords: amend_queries, archive_existing_runs, checkpoint, WAL, snapshot, checksum, activity lock

- id: workflow-independent-review
  title: [Independent review workflow](codebase.md#workflow-independent-review)
  anchor: workflow-independent-review
  purpose: Independent Datalinks review and collection-supervised review with settled per-paper evidence, chunk checkpoints, trace ownership and durable trial limits.
  keywords: fibrosis_review_trial, review_admission, settled_review, review_trial_chunks, TA_REVIEW_PAPER_LIMIT, review_metadata_policy, all_linked_complete, complete linked study metadata, review_deferred_reason, TA_RUNNER_MODE, sequential resume, review_model_calls, TA_REVIEW_TOKEN_LIMIT, TA_REVIEW_FAILURE_LIMIT, GEO platform, multi-series membership, TA_COLLECTION_OVERLAP, TA_METADATA_WORKERS, PublicationFrontier, legacy projection cache, family admission, publication reviewer, TracePublicationReviewResumer, collect_metadata, publication_limit, main_pipeline_phase, item deadline, bounded lock, incremental_review_progress, checkpoint reuse, provider pacing, defer_metadata_errors, metadata_summary, transient retry, terminal manual retry, require_resolved_metadata, available, partial, unavailable, error, pending, review_relevancy, reviewer identity, provider, model, generation, prompt digest, direct

- id: workflow-metadata-repair
  title: [Metadata resume, audit, and repair workflow](codebase.md#workflow-metadata-repair)
  anchor: workflow-metadata-repair
  purpose: Default metadata resume, offline audit, explicit tag repair, and checkpoint reuse.
  keywords: metadata worker, audit-enrichment-only, retry-tags, GEO, repair summary, partial, safe error

- id: workflow-fixed-runners
  title: [Archived fixed fibrosis runners](codebase.md#workflow-fixed-runners)
  anchor: workflow-fixed-runners
  purpose: Historical workflow boundary, retained assets, and canonical adapter replacement.
  keywords: archived, fibrosis, canonical GSK, retained theme, query catalog

- id: workflow-benchmarking
  title: [Benchmarking workflow](codebase.md#workflow-benchmarking)
  anchor: workflow-benchmarking
  purpose: Raw-query and reviewed-output exact recall from a shared trace/TSV plus trace-free cached thematic-review classification from a labeled identifier CSV.
  keywords: benchmark, offline, trace directory, SQLite, search_pages, TSV, CSV, DOI, PMID, exact match, partial, lower bound, hydration cache, thematic review, report

## Detailed and legacy-stable routes

- id: project-purpose-and-layout
  title: [Project Purpose And Layout](codebase.md#project-purpose-and-layout)
  anchor: project-purpose-and-layout
  purpose: Detailed package, interface, documentation, and test layout.
  keywords: purpose, layout, src, docs, tests, collector, filterer, harmonizer, wrappers

- id: runtime-and-packaging
  title: [Runtime And Packaging](codebase.md#runtime-and-packaging)
  anchor: runtime-and-packaging
  purpose: Python, setuptools, exact-platform hashed runtime lock, deterministic CycloneDX SBOM, fail-closed release evidence, independent v1 dependencies, editable install, tests, and console command.
  keywords: pyproject, Python 3.10, version 6.0.0, Agentic Curator 6, MSC 9, retained patch 3.2, msc_harmonization, pylock, SHA-256, CycloneDX, SBOM, advisory snapshot, signed artifact, security SLA, MSC MINiML 3.0/3.1, pytest, thematic-atlas

- id: public-api
  title: [Public API Route](codebase.md#public-api)
  anchor: public-api
  purpose: Preserved compatibility route for the package-root and Atlas import guidance.
  keywords: Atlas import, __version__, agentic-curator, archive_existing_runs

- id: live-api-provider-contracts
  title: [Live API Provider Contracts](codebase.md#live-api-provider-contracts)
  anchor: live-api-provider-contracts
  purpose: Owns opt-in Europe PMC, bioRxiv, and GEO provider checks.
  keywords: live_api, Europe PMC, bioRxiv, GEO, host allowlist, no retries

- id: benchmark-package
  title: [Benchmark Package](codebase.md#benchmark-package)
  anchor: benchmark-package
  purpose: Direct fibrosis query-recall, reviewed-recall, and review-classification runners, including shared inputs, read-only trace checkpoints, resumable link-graph/hydration/evidence checkpoints, targeted metadata retry, opt-in text-only scoring, privacy-safe audit, and generated output policy.
  keywords: benchmark_fibrosis_meta_pubs_query_recall, benchmark_fibrosis_meta_pubs_recall, benchmark_fibrosis_meta_pubs_review, PubMed GDS, link graph, SQLite, raw hydration cache, hydrate-only, retry-terminal-metadata, include-text-only, context stratification, pre-validation evidence, diagnostics, cache audit, search_pages, TSV, CSV, DOI, PMID, reference set, recall, classification, partial, benchmarks directory

- id: fibrosis-curation-theme
  title: [Fibrosis Curation Theme](codebase.md#fibrosis-curation-theme)
  anchor: fibrosis-curation-theme
  purpose: Fixed fibrosis scope, inclusion concepts, and review expectations.
  keywords: fibrosis, theme_fibrosis, transcriptomics, human, review-filter

- id: fibrosis-run-script
  title: [Archived Fibrosis Run Scripts](codebase.md#fibrosis-run-script)
  anchor: fibrosis-run-script
  purpose: Archive record and redirect to the canonical GSK workflow, with retained theme and query references.
  keywords: archived, canonical GSK, fibrosis, query catalog, theme

- id: cli-atlas
  title: [CLI Atlas](codebase.md#cli-atlas)
  anchor: cli-atlas
  purpose: Parser wiring, commands, options, logging precedence, and output behavior.
  keywords: argparse, collect-datasets, create-atlas, harmonize-datasets, resume, logging

- id: archive-reference
  title: [Archive Reference](codebase.md#archive-reference)
  anchor: archive-reference
  purpose: Clarifies that no source archive is tracked and distinguishes ignored resumable run archives.
  keywords: archive, previous_runs, runtime artifacts, version control, resumable

- id: test-and-verification-status
  title: [Test And Verification Status](codebase.md#test-and-verification-status)
  anchor: test-and-verification-status
  purpose: Current automated coverage and verification commands. Includes quick/full selection and coverage ownership.
  keywords: pytest, py_compile, mocked network, documentation, CLI, workflows, quick, --full, acceptance, shared test builders, coverage preservation

- id: atlas-workflow
  title: [Atlas Workflow](codebase.md#atlas-workflow)
  anchor: atlas-workflow
  purpose: Detailed Atlas signatures, tracing, resume, retries, amendments, outputs, and archival.
  keywords: Atlas, create_atlas, collect_datasets, harmonize_datasets, resume, retry, amend_queries

- id: collector
  title: [Collector](codebase.md#collector)
  anchor: collector
  purpose: Datalink, text, and PubMed-GDS discovery, repository routing, metadata collection, independent resume, and repair detail.
  keywords: AtlasCollector, TraceMetadataResumer, metadata_repository, PubMed GDS, link graph, GEO, ArrayExpress, retry tags

- id: filterer
  title: [Filterer](codebase.md#filterer)
  anchor: filterer
  purpose: Publication text mapping, direct and legacy review, filtering, and independent resume detail.
  keywords: AtlasFilterer, PublicationTextReviewer, review_strategy, publication_text_ref, review_filter

- id: harmonizer
  title: [Harmonizer](codebase.md#harmonizer)
  anchor: harmonizer
  purpose: Ontology workflow controls, work-key caching, degradation, concurrency, and fallback detail.
  keywords: AtlasHarmonizer, local_rag_ols, OperationStatusV2, degraded_stages, preferred ontology

- id: epmc-wrapper
  title: [Europe PMC Wrapper](codebase.md#epmc-wrapper)
  anchor: epmc-wrapper
  purpose: Search, pagination, deduplication, Datalinks/text/graph composition, publication text, checkpoint, and endpoint detail.
  keywords: EuropePMCWrapper, PubMedGDSLinkGraphWrapper, search, datalinks, PubMed GDS, ELink, ESummary, XML primary, JSON fallback, alternating rounds, request_delay, Retry-After, Scholix, fail closed, fullTextXML, ncbiBioC, preprintJATSXML, bioRxiv, medRxiv, accession extraction, abstract_regex, max_publications_per_query

- id: pubmed-gds-link-graph
  title: [PubMed-GDS Link Graph](codebase.md#pubmed-gds-link-graph)
  anchor: pubmed-gds-link-graph
  purpose: Exact batched NCBI PubMed-to-GDS-to-GSE discovery, checkpointing, provenance, filtering, and trace-version behavior.
  keywords: PubMedGDSLinkGraphWrapper, NCBI, ELink, ESummary, pubmed_gds, GDS UID, GSE, repeated id, checkpoint, discovery contract

- id: fulltext-accession-discovery
  title: [Publication-text Accession Discovery](codebase.md#fulltext-accession-discovery)
  anchor: fulltext-accession-discovery
  purpose: Default-on deterministic publication-text accession extraction and its merge boundary with Datalinks and always-on PubMed-GDS discovery.
  keywords: scrape_fulltext_accessions, fulltext_regex, abstract_regex, ncbi_pubmed_gds, preprint JATS, discovery_sources, GEO, ArrayExpress, BioStudies, BioProject, INSDC, BioSample

- id: rate-handling
  title: [Rate Handling](codebase.md#rate-handling)
  anchor: rate-handling
  purpose: Shared injectable HTTP policy for profile timeouts, egress/redirect/body/aggregate ceilings, per-call retry limits, endpoint cadence, and Retry-After behavior.
  keywords: RequestPolicy, ResourceProfile, HTTPS, host allowlist, redirects, aggregate bytes, retry, per-call max_retries, wait, Retry-After, HTTP-date, bounded delay, timeout, EuropePMCWrapper, GEOWrapper

- id: arrayexpress-wrapper
  title: [ArrayExpress Wrapper](codebase.md#arrayexpress-wrapper)
  anchor: arrayexpress-wrapper
  purpose: In-memory BioStudies MAGE-TAB collection through the strict MSC MINiML 3.0/3.1 transport boundary, versioned checkpoints, and offline availability overlay.
  keywords: ArrayExpressWrapper, E-MTAB, E-GEOD, E-MEXP, BioStudies, ae2json, MINiMLPackage, series.protocols, series.assay_paths, checkpoint version 2, arrayexpress_metadata

- id: geo-wrapper
  title: [GEO Wrapper](codebase.md#geo-wrapper)
  anchor: geo-wrapper
  purpose: GEO normalization, NCBI lookup, MINiML conversion, optional identifier enrichment, checkpoints, repair, and record shape.
  keywords: GEOWrapper, enrich_metadata, GSE, GSM, GDS, GPL, NCBI, MINiML, PubMed, SRA, ENA, enrichment_mode none

- id: operational-events-v1
  title: [Operational Events V1](codebase.md#operational-events-v1)
  anchor: operational-events-v1
  purpose: Shared redacted event envelope, SQLite authority, JSONL/logging sinks, and JSON/Prometheus metric export.
  keywords: OperationalEventEmitter, schema 1.0, JSONL, structured logging, redaction, metrics, Prometheus, AtlasRunStore

- id: resume-dependency-wiring
  title: [Resume Dependency Wiring](codebase.md#resume-dependency-wiring)
  anchor: resume-dependency-wiring
  purpose: One-way injected factory registration that removes collector/filterer mutual and method-local imports.
  keywords: TraceMetadataResumer, TracePublicationReviewResumer, dependency direction, factory, import cycle, injection

- [MSC 6 source migration](codebase.md#msc6-source-migration): direct source services, imports, checkpoints, metrics.

- [MSC 6 direct integration](codebase.md#msc6-direct-integration): owning services, direct consumer migration, preserved data contracts, checkpoint evidence and coordinated run transition. Keywords: MSC6, injection, reader, metrics, source evidence, release.

- [MSC 7 export policy](codebase.md#msc7-export-policy): canonical Atlas metadata, converter-owned replacement_profile, Curator 5 interfaces, hz exports, major-version migration.

- [MINiML v3-only cutover](codebase.md#miniml-v3-only-cutover): MSC 8 and consumer 6 release; v2 rejection, direct source import, removed migration APIs, saved-input guidance, provenance, tests and checkpoint separation.

- [MAGE-TAB source evidence v2](codebase.md#magetab-source-evidence-v2): lossless MSC catalogue checkpoint/restoration, legacy accession recollection and old-runtime compatibility. Keywords: MAGETabInput, file_catalogue, source evidence, SourceEvidenceCompatibilityError, v2.

- [Workflow ownership](codebase.md#workflow-ownership): Atlas facade delegation, operation-local workflow objects, subclass compatibility and pause ownership. Keywords: workflows, CreateAtlasWorkflow, CollectDatasetsWorkflow, ResumeAtlasWorkflow, AtlasPauseController.

- [Typed stage operations](codebase.md#typed-stage-operations): shared discovery/metadata/text/review/harmonization request/result boundaries and legacy adapters. Keywords: stages, StagePort, MetadataRequest, ReviewResult, HarmonizationResult.

- [Runtime construction and management](codebase.md#runtime-construction-and-management): shared lazy builders, explicit service lifetimes, trace-bound run operations and read-only snapshots. Keywords: AtlasRuntimeFactory, bootstrap, AtlasRunManager, request_retries, read_checkpoint_snapshot.

- [Package boundaries and compatibility](codebase.md#package-boundaries-and-compatibility): current implementation layout and stable legacy imports. Keywords: domain, workflows, stages, integrations, runtime, publication, cli, compatibility exports.

- id: curation-policy-v11
  title: [Curation policy and Atlas 1.1](codebase.md#curation-policy-v11)
  anchor: curation-policy-v11
  purpose: Existing filtering, historical policy transport, criterion limits and checkpoint invalidation.
  keywords: max_review_criteria, MAX_CRITERIA, review contract 13, historical publication_policy, confidence, Atlas 1.2, MINiML 3.1, egress

- [MSC 9 metadata pipeline](codebase.md#msc9-metadata-pipeline): typed preparation/runtime options, canonical converter, independent expansion, partial outcomes, consumer migration and preserved checkpoints.

- [Atlas 1.2 fidelity and independent outcomes](codebase.md#atlas12-reliability): metadata/review/harmonization status, legacy review-text round trips, criterion evidence, assessments, occurrence projection, aliases, source observations, valid platform references, global accessions, study-qualified sample names and unresolved identity counts.

- [Myositis merge-review repairs](myositis-case-study.md#merge-review-repairs): historical review fidelity, study-scoped sample inventory, diagnostic sink failures, offline compatibility verification and preserved benchmark execution revisions.

- [Model diagnostic attribution](codebase.md#model-diagnostic-attribution): publication/accession/target context, call IDs, safe errors, validation evidence, failed review attempts, unscored ambiguous agreement, phase lifecycle logs and whole-conversion versus transport retries.

- id: atlas-correctness-contract
  title: [Native target identity and sample-role accounting](codebase.md#atlas-correctness-contract)
  anchor: atlas-correctness-contract
  purpose: Canonical/legacy target IDs, conflict diagnostics, retained resolution joins and analysis/context/total sample counts.
  keywords: id, target_id, target groups, occurrences_without_target_id, msc_sample_selection, source fidelity, scientific acceptance

- [Fibrosis study evidence and recovery](codebase.md#fibrosis-study-evidence-and-recovery) covers study admission, batched repairs, collection completeness and review holds.
