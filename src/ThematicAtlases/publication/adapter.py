"""Assemble the canonical Atlas v1 document at the application boundary."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict, replace
from typing import Any

from ThematicAtlases.domain import (
    AtlasConfig,
    AtlasDocument,
    AtlasIdentity,
    AtlasRun,
    AtlasSummary,
    Dataset,
    DatasetStatus,
    Diagnostic,
    DiagnosticSeverity,
    HarmonizationResult,
    HarmonizationTarget,
    Judgement,
    OntologyMatch,
    Publication,
    PublicationReview,
    PublicationPolicy,
    ReviewCriterion,
    RunStatus,
)
from ThematicAtlases.miniml_boundary import canonicalize_atlas_metadata
from meta_standards_converter.runtime_contracts import (
    CompletenessStatus,
    EvidenceConfidence,
    ExecutionStatus,
    OperationStatusV2,
    PublicationDisposition,
    SafeErrorEnvelope,
    ValidationStatus,
)


class AtlasDocumentAdapter:
    """Translate mature stage mappings into one validated public document."""

    def assemble(
        self,
        legacy: Mapping[str, Any],
        *,
        atlas_metadata: Mapping[str, Any],
        run_id: str,
        created_at: str,
        theme: str,
        config: Mapping[str, Any],
        run_status: RunStatus,
        harmonization_details: list[Mapping[str, Any]] | None = None,
    ) -> AtlasDocument:
        records = legacy.get("accessions", [])
        if not isinstance(records, list):
            raise ValueError("legacy accessions must be a list")
        text_map = legacy.get("publication_texts", {})
        if not isinstance(text_map, Mapping):
            raise ValueError("legacy publication_texts must be an object")

        from agentic_curator.curators.thematic_reviewer import fibrosis_policy
        from ThematicAtlases.filterer.fibrosis_review import reconcile, associations
        scientific = fibrosis_policy.applies(theme or atlas_metadata.get("theme"))
        if scientific:
            text_map = reconcile(records, text_map)
        publications, publication_by_reference = self._publications(records, text_map)
        detail_by_dataset = {
            str(item.get("datalink_id")): item
            for item in harmonization_details or []
            if isinstance(item, Mapping) and item.get("datalink_id")
        }
        datasets = tuple(
            self._dataset(
                record,
                ordinal,
                publication_by_reference,
                detail_by_dataset.get(str(record.get("datalink_id"))),
            )
            for ordinal, record in enumerate(records)
            if isinstance(record, Mapping)
        )
        if scientific:
            by_id = {p.publication_id: p for p in publications}
            datasets = tuple(replace(dataset, publication_review_status=associations(dataset, by_id))
                             for dataset in datasets)
        options = {
            str(key): deepcopy(value)
            for key, value in config.items()
            if key not in {"queries", "metadata_repositories"}
        }
        atlas_id = str(
            atlas_metadata.get("atlas_id") or f"atlas-{run_id}"
        ).strip()
        title = str(
            atlas_metadata.get("title") or theme or "Thematic atlas"
        ).strip()
        queries = tuple(str(item).strip() for item in config.get("queries") or ())
        resolved_theme = str(
            theme
            or atlas_metadata.get("theme")
            or next((item for item in queries if item), "")
            or title
        ).strip()
        if run_status is RunStatus.COMPLETE:
            required_review = config.get('thematic_review', bool(theme)) and bool(theme)
            missing_review = required_review and (any(not d.publication_ids for d in datasets) or any(
                p.review is None or p.review.judgement is None or (p.review.status is not None and (
                    p.review.status.execution is not ExecutionStatus.SUCCEEDED
                    or p.review.status.completeness is not CompletenessStatus.COMPLETE))
                for p in publications))
            partial_projection = any(d.harmonization and (
                d.harmonization.status.execution in {ExecutionStatus.DEGRADED, ExecutionStatus.FAILED}
                or d.harmonization.status.completeness is CompletenessStatus.PARTIAL) for d in datasets)
            if missing_review or partial_projection:
                run_status = RunStatus.PARTIAL
        document = AtlasDocument(
            atlas=AtlasIdentity(
                atlas_id=atlas_id,
                title=title,
                theme=resolved_theme,
            ),
            run=AtlasRun(
                run_id=run_id,
                created_at=created_at,
                config=AtlasConfig(
                    queries=queries,
                    metadata_repositories=tuple(
                        config.get("metadata_repositories") or ()
                    ),
                    options=options,
                ),
                status=run_status,
            ),
            datasets=datasets,
            publications=publications,
            summary=AtlasSummary(
                dataset_count=len(datasets),
                publication_count=len(publications),
                completed_dataset_count=sum(
                    item.status == DatasetStatus.HARMONIZED for item in datasets
                ),
                failed_dataset_count=sum(
                    item.status == DatasetStatus.FAILED for item in datasets
                ),
            ),
        )
        document.validate()
        return document

    def to_legacy(self, document: AtlasDocument) -> dict[str, Any]:
        """Project v1 into the minimal internal shape used by harmonization."""
        document.validate()
        publications = {
            item.publication_id: item for item in document.publications
        }
        records = []
        for dataset in document.datasets:
            metadata = deepcopy(dict(dataset.metadata))
            if set(metadata) == {"packages"} and isinstance(
                metadata["packages"], list
            ):
                metadata = deepcopy(metadata["packages"])
            record: dict[str, Any] = {
                "datalink_id": dataset.dataset_id,
                "metadata_repository": dataset.source_repository,
                "accession_repository": dataset.accession_repository,
                "metadata_status": self._legacy_metadata_status(dataset),
                "metadata_operation_status": dataset.metadata_status.to_dict() if dataset.metadata_status else None,
                "accession_metadata": metadata or None,
                "publications": [
                    self._legacy_publication(publications[publication_id])
                    for publication_id in dataset.publication_ids
                ],
            }
            if dataset.harmonization is None:
                record["ontology_harmonization_run_status"] = "not_run"
            else:
                operation_status = dataset.harmonization.status
                record["ontology_harmonization_status"] = operation_status.to_dict()
                record["ontology_harmonization_run_status"] = (
                    "completed"
                    if operation_status.execution in {
                        ExecutionStatus.SUCCEEDED,
                        ExecutionStatus.DEGRADED,
                    }
                    else "error"
                    if operation_status.execution is ExecutionStatus.FAILED
                    else "not_run"
                )
                if operation_status.errors:
                    record["ontology_harmonization_error"] = (
                        operation_status.errors[0].to_dict()
                    )
            records.append(record)

        publication_texts = {
            item.publication_id: self._legacy_publication_text(item)
            for item in document.publications
        }
        return {"accessions": records, "publication_texts": publication_texts}

    def _dataset(
        self,
        record: Mapping[str, Any],
        ordinal: int,
        publication_by_reference: Mapping[str, str],
        details: Mapping[str, Any] | None,
    ) -> Dataset:
        dataset_id = str(record.get("datalink_id") or "").strip()
        if not dataset_id:
            raise ValueError("dataset record has no datalink_id")
        repository = str(
            record.get("metadata_repository")
            or record.get("datalink_id_scheme")
            or "unknown"
        ).lower()
        raw_metadata = record.get("accession_metadata")
        if isinstance(raw_metadata, Mapping):
            metadata: Mapping[str, Any] = canonicalize_atlas_metadata(raw_metadata)
        elif isinstance(raw_metadata, list) and all(
            isinstance(item, Mapping) for item in raw_metadata
        ):
            metadata = canonicalize_atlas_metadata({"packages": raw_metadata})
        else:
            metadata = {}

        publication_ids = []
        for publication in record.get("publications", []):
            if not isinstance(publication, Mapping):
                continue
            reference = self._publication_reference(publication)
            publication_id = publication_by_reference.get(reference)
            if publication_id and publication_id not in publication_ids:
                publication_ids.append(publication_id)

        operation_status = self._operation_status(record, details)
        status = self._dataset_status(
            record,
            metadata,
            publication_ids,
            operation_status,
        )
        diagnostics = list(self._diagnostics(record, operation_status))
        harmonization = self._harmonization(details, operation_status, metadata, diagnostics)
        if record.get('metadata_conflicts'):
            diagnostics.append(Diagnostic('metadata_alias_conflict',
                'Verified aliases supplied conflicting metadata; alternatives retained in collection evidence.',
                DiagnosticSeverity.WARNING))
        accession_repository = record.get('accession_repository')
        if accession_repository is None:
            from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry
            try:
                accession_repository = RepositoryCapabilityRegistry().for_accession(dataset_id).repository_id
            except ValueError:
                pass
        return Dataset(
            dataset_id=dataset_id,
            source_repository=repository,
            source_ordinal=ordinal,
            status=status,
            metadata=metadata,
            publication_ids=tuple(publication_ids),
            harmonization=harmonization,
            diagnostics=tuple(diagnostics),
            accession_repository=accession_repository,
            metadata_status=self._metadata_status(record),
        )

    @staticmethod
    def _dataset_status(
        record: Mapping[str, Any],
        metadata: Mapping[str, Any],
        publication_ids: list[str],
        operation_status: OperationStatusV2 | None,
    ) -> DatasetStatus:
        metadata_status = str(record.get("metadata_status") or "").lower()
        if operation_status and operation_status.execution in {
            ExecutionStatus.SUCCEEDED,
            ExecutionStatus.DEGRADED,
        }:
            return DatasetStatus.HARMONIZED
        if (
            operation_status
            and operation_status.execution is ExecutionStatus.FAILED
        ) or metadata_status in {"error", "failed"}:
            return DatasetStatus.FAILED
        if metadata:
            return DatasetStatus.COLLECTED
        return DatasetStatus.DISCOVERED

    @staticmethod
    def _metadata_status(record: Mapping[str, Any]) -> OperationStatusV2 | None:
        raw_status = record.get('metadata_operation_status')
        evidence = record.get('collection_evidence')
        held = isinstance(evidence, Mapping) and evidence.get('state') != 'complete'
        if isinstance(raw_status, Mapping):
            status = OperationStatusV2.from_dict(raw_status)
            if held and status.completeness is CompletenessStatus.COMPLETE:
                return replace(status, completeness=CompletenessStatus.PARTIAL, publication=PublicationDisposition.REVIEW_REQUIRED)
            return status
        state = record.get('metadata_status')
        if held and state == 'available':
            state = 'partial'
        if state not in {'available', 'partial', 'unavailable', 'error', 'failed', 'pending', 'unsupported'}:
            return None
        conversion = record.get('metadata_conversion') or {}
        outcome = conversion.get('outcome') or {}
        execution = (ExecutionStatus.SUCCEEDED if state in {'available', 'unavailable'} else
                     ExecutionStatus.DEGRADED if state == 'partial' else
                     ExecutionStatus.FAILED if state in {'error', 'failed'} else ExecutionStatus.NOT_RUN)
        completeness = (CompletenessStatus.PARTIAL if state == 'partial' else
                        CompletenessStatus.EMPTY if state in {'unavailable', 'unsupported', 'pending'} else
                        CompletenessStatus(outcome.get('completeness', 'unknown')))
        validation = ValidationStatus(outcome.get('validation', 'not_run'))
        from ThematicAtlases.runtime.metadata_recovery import provider_issues
        latest = conversion.get('last_failure') or outcome
        raw_errors = [latest['error']] if isinstance(latest.get('error'), Mapping) else []
        raw_errors.extend(issue['error'] for issue in provider_issues(conversion))
        errors = {error.get('correlation_id'): SafeErrorEnvelope.from_dict(error) for error in raw_errors}
        return OperationStatusV2(execution, completeness, EvidenceConfidence.NOT_ASSESSED,
            validation, PublicationDisposition.REVIEW_REQUIRED if state in {'partial', 'available'} else
            PublicationDisposition.BLOCKED if execution is ExecutionStatus.FAILED else PublicationDisposition.NOT_REQUESTED,
            f'metadata_{state}', tuple(errors.values()))

    @staticmethod
    def _legacy_metadata_status(dataset: Dataset) -> str:
        status = dataset.metadata_status
        if status is None:
            return 'unknown'
        if dataset.metadata:
            return 'partial' if status.completeness is CompletenessStatus.PARTIAL or status.execution in {
                ExecutionStatus.DEGRADED, ExecutionStatus.FAILED} else 'available'
        return ('error' if status.execution is ExecutionStatus.FAILED else 'pending'
                if status.execution is ExecutionStatus.NOT_RUN else 'unavailable')

    @staticmethod
    def _diagnostics(
        record: Mapping[str, Any],
        operation_status: OperationStatusV2 | None,
    ) -> tuple[Diagnostic, ...]:
        diagnostics = []
        for error in operation_status.errors if operation_status else ():
            location = f" at {error.stage}" if error.stage else ""
            item = f" (item {error.item_id})" if error.item_id else ""
            diagnostics.append(
                Diagnostic(
                    code="harmonization_failed",
                    message=(
                        f"harmonization failed: {error.error_type}{location}{item}"
                    ),
                )
            )
        metadata_status = str(record.get("metadata_status") or "").lower()
        from ThematicAtlases.runtime.metadata_recovery import provider_issues
        for issue in provider_issues(record.get('metadata_conversion') or {}):
            error = issue['error']
            diagnostics.append(Diagnostic(code=issue['reason'], severity=DiagnosticSeverity.WARNING,
                message=f"{error.get('provider')}: {issue.get('operation')}: {error.get('error_type')}; retry={error.get('retry_category')}"))
        if metadata_status in {"error", "failed", "unsupported"}:
            diagnostics.append(
                Diagnostic(
                    code="metadata_collection_status",
                    message=f"metadata status {metadata_status}",
                )
            )
        if metadata_status == "partial":
            repair = record.get("metadata_repair_summary")
            attempts = repair.get("attempt_count") if isinstance(repair, Mapping) else None
            failures = repair.get("failed_count") if isinstance(repair, Mapping) else None
            if (
                isinstance(attempts, int)
                and not isinstance(attempts, bool)
                and attempts >= 0
                and isinstance(failures, int)
                and not isinstance(failures, bool)
                and 0 <= failures <= attempts
            ):
                message = (
                    "metadata enrichment repair completed partially: "
                    f"{failures} of {attempts} attempts failed"
                )
            else:
                message = "metadata enrichment repair completed partially"
            conversion_partial = isinstance(record.get("metadata_conversion"), Mapping)
            diagnostics.append(
                Diagnostic(
                    code="metadata_conversion_partial" if conversion_partial else "metadata_repair_partial",
                    message="metadata conversion is partial; retaining valid metadata" if conversion_partial else message,
                    severity=DiagnosticSeverity.WARNING,
                )
            )
        if (
            operation_status
            and operation_status.execution is ExecutionStatus.DEGRADED
        ):
            diagnostics.append(
                Diagnostic(
                    code="harmonization_degraded",
                    message=(
                        "harmonization completed with degraded execution; "
                        f"reason={operation_status.terminal_reason}"
                    ),
                    severity=DiagnosticSeverity.WARNING,
                )
            )
        return tuple(diagnostics)

    def _publications(
        self,
        records: list[Any],
        text_map: Mapping[str, Any],
    ) -> tuple[tuple[Publication, ...], dict[str, str]]:
        candidates: dict[str, dict[str, Any]] = {}
        aliases: dict[str, str] = {}
        required_evidence = {}
        for raw_record in records:
            if not isinstance(raw_record, Mapping):
                continue
            for raw in raw_record.get("publications", []):
                if not isinstance(raw, Mapping):
                    continue
                reference = self._publication_reference(raw)
                if not reference:
                    continue
                publication_id = reference
                aliases[reference] = publication_id
                evidence = raw_record.get('collection_evidence')
                if isinstance(evidence, Mapping):
                    required_evidence.setdefault(publication_id, []).append(evidence)
                for identifier_field in ("pmid", "pmcid", "doi", "epmc_id"):
                    if raw.get(identifier_field):
                        aliases[str(raw[identifier_field])] = publication_id
                candidates.setdefault(publication_id, {}).update(dict(raw))
        for reference, raw in text_map.items():
            publication_id = aliases.get(str(reference), str(reference))
            aliases[str(reference)] = publication_id
            if isinstance(raw, Mapping):
                candidates.setdefault(publication_id, {}).update(dict(raw))

        publications = []
        for publication_id, candidate in candidates.items():
            review = candidate.get('agentic_curator')
            if isinstance(review, Mapping) and review.get('review_status') == 'completed':
                proof = review.get('collection_evidence') or {}
                for evidence in required_evidence.get(publication_id, ()):
                    if (evidence.get('state') != 'complete' or not evidence.get('digest') or
                            proof.get(evidence.get('study')) != evidence):
                        review = None
                        break
            abstract = (
                candidate.get("text")
                if candidate.get("text_source") == "abstract"
                else candidate.get("abstractText") or candidate.get("abstract")
            )
            publications.append(
                Publication(
                    publication_id=publication_id,
                    title=self._optional_text(candidate.get("title")),
                    abstract=self._optional_text(abstract),
                    review=self._publication_review(review),
                )
            )
        return tuple(publications), aliases

    @staticmethod
    def _publication_reference(publication: Mapping[str, Any]) -> str:
        direct = publication.get("publication_text_ref")
        if direct:
            return str(direct)
        for field, prefix in (
            ("pmid", "PMID"),
            ("pmcid", "PMCID"),
            ("doi", "DOI"),
            ("epmc_id", "EPMC"),
        ):
            if publication.get(field):
                return f"{prefix}:{publication[field]}"
        return ""

    def _publication_review(self, value: Any) -> PublicationReview | None:
        if not isinstance(value, Mapping):
            return None
        normalized = "_".join(
            str(value.get("judgement") or "").lower().replace("-", " ").split()
        )
        status = OperationStatusV2.from_dict(value['status']) if isinstance(value.get('status'), Mapping) else None
        failed = value.get('review_status') == 'failed' or (status is not None and status.execution is ExecutionStatus.FAILED)
        not_run = value.get('review_status') in {'not_run', 'unreviewed'} or (status is not None and status.execution is ExecutionStatus.NOT_RUN)
        if normalized not in {item.value for item in Judgement} and not (failed or not_run):
            return None
        confidence = self._optional_text(value.get("confidence"))
        if failed or not_run or confidence not in {"low", "medium", "high"}:
            confidence = None
        policy = value.get("publication_policy")
        passed = {
            Judgement.RELEVANT.value: True,
            Judgement.NOT_RELEVANT.value: False,
            Judgement.UNSURE.value: None,
        }.get(normalized) if not (failed or not_run) else None
        reasoning = value.get("reasoning")
        if not isinstance(reasoning, str):
            reasoning = None
        criterion = ReviewCriterion(
            criterion="thematic_relevance",
            passed=passed,
            confidence=confidence,
            evidence=None,
        )
        # Internal native-to-legacy transport keeps stored criterion evidence
        # separate from AC's criterion definitions and model reasoning.
        if 'native_review_criteria' in value:
            criteria = tuple(ReviewCriterion(**item) for item in value['native_review_criteria'])
        else:
            criteria = (criterion,)
        if failed or not_run:
            criteria = tuple(replace(item, passed=None, confidence=None) for item in criteria)
        raw_evidence = value.get("evidences", []) or []
        if isinstance(raw_evidence, Mapping):
            raw_evidence = raw_evidence.get("evidences", [])
        if not isinstance(raw_evidence, (list, tuple)):
            raw_evidence = []
        evidence = []
        for item in raw_evidence:
            evidence.append(dict(item) if isinstance(item, Mapping) else {"text": str(item)})
        if status is None and (failed or not_run or value.get('review_status') == 'completed'):
            errors = ()
            if isinstance(value.get('error'), Mapping):
                import hashlib
                import json
                error = dict(value['error'])
                error.setdefault('contract_version', '1.0')
                error.setdefault('correlation_id', hashlib.sha256(json.dumps(error, sort_keys=True).encode()).hexdigest())
                errors = (SafeErrorEnvelope.from_dict(error),)
            status = OperationStatusV2(
                ExecutionStatus.FAILED if failed else ExecutionStatus.NOT_RUN if not_run else ExecutionStatus.SUCCEEDED,
                CompletenessStatus.EMPTY if failed or not_run else CompletenessStatus.COMPLETE,
                EvidenceConfidence.NOT_ASSESSED if failed or not_run else EvidenceConfidence(confidence or 'not_assessed'),
                ValidationStatus.NOT_RUN if not_run else ValidationStatus.INVALID if failed else ValidationStatus.VALID,
                PublicationDisposition.REVIEW_REQUIRED,
                'review_failed' if failed else 'review_not_run' if not_run else 'review_completed', errors)
        return PublicationReview(
            judgement=None if failed or not_run else Judgement(normalized),
            confidence=confidence,
            policy=PublicationPolicy(**policy) if policy is not None and not (failed or not_run) else None,
            criteria=criteria,
            evidence=tuple(evidence),
            status=status,
            reasoning=reasoning,
            criteria_definitions=tuple(deepcopy(value.get('criteria') or [])) if not (failed or not_run) else (),
            accession_assessments=tuple(deepcopy(value.get('accession_assessments') or [])) if not (failed or not_run) else (),
            review_revision=value.get('review_revision'),
            evidence_contract_version=value.get('evidence_contract_version'),
        )

    @staticmethod
    def _operation_status(
        record: Mapping[str, Any], details: Mapping[str, Any] | None
    ) -> OperationStatusV2 | None:
        raw_record = record.get("ontology_harmonization_status")
        raw_details = details.get("status") if isinstance(details, Mapping) else None
        record_status = (
            OperationStatusV2.from_dict(raw_record)
            if isinstance(raw_record, Mapping)
            else None
        )
        detail_status = (
            OperationStatusV2.from_dict(raw_details)
            if isinstance(raw_details, Mapping)
            else None
        )
        if (
            record_status is not None
            and detail_status is not None
            and record_status != detail_status
        ):
            raise ValueError("contradictory harmonization status payloads")
        return record_status or detail_status

    def _harmonization(
        self,
        details: Mapping[str, Any] | None,
        operation_status: OperationStatusV2 | None,
        metadata: Mapping[str, Any] | None = None,
        diagnostics: list[Diagnostic] | None = None,
    ) -> HarmonizationResult | None:
        if operation_status is None:
            return None
        details = details if isinstance(details, Mapping) else {}
        source_provenance = details.get('source_provenance') or {}
        document = metadata.get('packages') if metadata and 'packages' in metadata else metadata
        proof_error = None
        if not source_provenance and details.get('source_metadata') is not None and details.get('harmonization_patch'):
            from meta_standards_converter.miniml import apply_miniml_harmonization_patch_with_provenance
            try:
                replay = apply_miniml_harmonization_patch_with_provenance(details['source_metadata'], details['harmonization_patch'])
                if replay.document != document:
                    raise ValueError('frozen patch replay differs from exported metadata')
                source_provenance = replay.provenance()
            except (ValueError, TypeError, KeyError) as error:
                proof_error = str(error)
        if source_provenance:
            from meta_standards_converter.miniml import miniml_source_fingerprint
            try:
                if miniml_source_fingerprint(document) != source_provenance['result_sha256']:
                    raise ValueError('pointer provenance result fingerprint differs')
            except (ValueError, TypeError, KeyError) as error:
                proof_error = str(error)

        def annotated(value):
            if isinstance(value, Mapping):
                return any(str(k).startswith('hz_') or k == 'msc_harmonization' or annotated(v) for k, v in value.items()) or str(value.get('name', value.get('tag', ''))).startswith('hz_')
            return isinstance(value, (list, tuple)) and any(annotated(v) for v in value)

        # Old unmodified documents have identity positions. Annotated legacy
        # documents require frozen-input replay; label equality is not proof.
        needs_proof = not source_provenance and annotated(document)
        identity_fingerprint = None
        if not source_provenance and not needs_proof and document is not None:
            import hashlib
            import json
            identity_fingerprint = hashlib.sha256(json.dumps(document, sort_keys=True,
                separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        targets = []
        unresolved = 0
        for raw in details.get("harmonization_targets", []) or []:
            if not isinstance(raw, Mapping):
                unresolved += 1
                continue
            occurrences = raw.get('occurrences') or [raw]
            for occurrence in occurrences:
                path = ''
                try:
                    identifier = raw.get('id') or raw.get('target_id')
                    if raw.get('id') and raw.get('target_id') and raw['id'] != raw['target_id']:
                        raise ValueError('conflicting target identifier aliases')
                    if identifier is not None and (not isinstance(identifier, str) or not identifier.strip()):
                        raise ValueError('invalid target identifier')
                    path = str(occurrence.get('pre_hz_label_path') or occurrence.get('path') or
                               occurrence.get('json_path') or occurrence.get('pre_hz_field_path') or '')
                    if not path.startswith('/'):
                        raise ValueError('missing source pointer')
                    original_pointer = path
                    if proof_error or needs_proof:
                        raise ValueError(proof_error or 'source pointer provenance unavailable')
                    if source_provenance:
                        path = source_provenance['source_pointer_map'][original_pointer]
                    if metadata is not None:
                        if 'packages' in metadata and path.split('/')[1].isdigit():
                            path = '/packages' + path
                        source = self._source_value(metadata, path)
                        if isinstance(source, (Mapping, list, tuple)) or source is None or not str(source).strip():
                            raise ValueError('source pointer is not a scalar value')
                        raw_value = str(source)
                        if source_provenance:
                            original_value = source_provenance['source_values'][original_pointer]
                            if type(original_value) is not type(source) or original_value != source:
                                raise ValueError('mapped pointer differs from original source value')
                            raw_value = str(original_value)
                        if raw.get('raw_value') is not None and str(raw['raw_value']) != raw_value:
                            raise ValueError('declared raw value contradicts source pointer')
                    else:
                        raise ValueError('source metadata unavailable; target association cannot be proved')
                    provenance = {k: deepcopy(raw[k]) for k in
                        ('source', 'target_derivation', 'derivation_type', 'derivation', 'review_state',
                         'fallback_reason', 'pre_hz_field', 'pre_hz_label') if k in raw}
                    provenance.update(target_id=identifier, occurrence=deepcopy(dict(occurrence)))
                    resolutions = [r for r in details.get('harmonization_resolutions', [])
                                   if isinstance(r, Mapping) and identifier and (r.get('id') or r.get('target_id')) == identifier]
                    if len(resolutions) > 1:
                        raise ValueError('ambiguous retained target resolutions')
                    if len(resolutions) == 1 and resolutions[0].get('id') and resolutions[0].get('target_id') and resolutions[0]['id'] != resolutions[0]['target_id']:
                        raise ValueError('conflicting target identifier aliases in retained resolution')
                    if len(resolutions) == 1:
                        provenance['resolution'] = deepcopy(dict(resolutions[0]))
                    provenance['original_pointer'] = original_pointer
                    if source_provenance:
                        provenance['source_sha256'] = source_provenance['source_sha256']
                    elif identity_fingerprint:
                        provenance['source_sha256'] = identity_fingerprint
                        provenance['source_fingerprint_basis'] = 'unannotated_source_json'
                    targets.append(HarmonizationTarget(raw_value, path,
                        self._ontology_match(raw.get('match') or raw), provenance))
                except (KeyError, IndexError, TypeError, ValueError) as error:
                    unresolved += 1
                    if diagnostics is not None:
                        diagnostics.append(Diagnostic('harmonization_projection_unresolved',
                            f'Target {raw.get("id", "unknown")}: {error}', path=path or None))
        if unresolved:
            operation_status = replace(operation_status,
                execution=ExecutionStatus.DEGRADED if operation_status.execution is ExecutionStatus.SUCCEEDED else operation_status.execution,
                completeness=CompletenessStatus.PARTIAL,
                publication=PublicationDisposition.REVIEW_REQUIRED,
                terminal_reason='harmonization_projection_unresolved')
        return HarmonizationResult(
            targets=tuple(targets),
            status=operation_status,
        )

    @staticmethod
    def _source_value(metadata: Any, pointer: str) -> Any:
        value = metadata
        for part in pointer[1:].split('/'):
            part = part.replace('~1', '/').replace('~0', '~')
            if isinstance(value, list):
                if not part.isdigit() or (len(part) > 1 and part.startswith('0')):
                    raise ValueError('invalid source array index')
                value = value[int(part)]
            else:
                value = value[part]
        return value

    @staticmethod
    def _ontology_match(value: Any) -> OntologyMatch | None:
        if not isinstance(value, Mapping):
            return None
        if value.get("ontology_match") is False:
            return None
        lookup = value.get("ontology_lookup")
        source = lookup if isinstance(lookup, Mapping) else value
        label = (
            source.get("title")
            or source.get("matched_label")
            or source.get("label")
            or value.get("hz_label")
        )
        accession = (
            source.get("accession")
            or source.get("id")
            or source.get("matched_accession")
            or value.get("ontology_term_id")
        )
        framework = (
            source.get("ontology_id")
            or source.get("framework")
            or source.get("ontology")
            or value.get("ontology_id")
        )
        if not all((label, accession, framework)):
            return None
        confidence = source.get("confidence") or value.get("confidence")
        if confidence is None:
            judgement = value.get("ontology_ols_result")
            if isinstance(judgement, Mapping):
                confidence = judgement.get("confidence")
        return OntologyMatch(
            label=str(label),
            accession=str(accession),
            framework=str(framework),
            confidence=AtlasDocumentAdapter._optional_text(confidence),
        )

    @staticmethod
    def _legacy_publication(publication: Publication) -> dict[str, Any]:
        result = {
            "publication_text_ref": publication.publication_id,
            "title": publication.title,
        }
        if publication.abstract:
            result["abstractText"] = publication.abstract
        return result

    @staticmethod
    def _legacy_publication_text(publication: Publication) -> dict[str, Any]:
        result: dict[str, Any] = {"title": publication.title}
        if publication.abstract:
            result.update(text=publication.abstract, text_source="abstract")
        if publication.review is not None:
            reasoning = publication.review.reasoning
            if reasoning is None:
                reasoning = next((item.evidence for item in publication.review.criteria
                                  if item.criterion == 'thematic_relevance' and item.evidence is not None), None)
            result["agentic_curator"] = {
                "judgement": publication.review.judgement.value if publication.review.judgement else None,
                "confidence": publication.review.confidence,
                **({"publication_policy": asdict(publication.review.policy)}
                   if publication.review.policy is not None else {}),
                "reasoning": reasoning,
                "native_review_criteria": [asdict(item) for item in publication.review.criteria],
                "evidences": [dict(item) for item in publication.review.evidence],
                "criteria": [deepcopy(dict(item)) for item in publication.review.criteria_definitions],
                "accession_assessments": [deepcopy(dict(item)) for item in publication.review.accession_assessments],
                "review_revision": publication.review.review_revision,
                "evidence_contract_version": publication.review.evidence_contract_version,
            }
            if publication.review.status is not None:
                review = result['agentic_curator']
                review['status'] = publication.review.status.to_dict()
                review['review_status'] = ('failed' if publication.review.status.execution is ExecutionStatus.FAILED
                    else 'not_run' if publication.review.status.execution is ExecutionStatus.NOT_RUN else 'completed')
                if publication.review.status.errors:
                    review['error'] = publication.review.status.errors[0].to_dict()
            result['agentic_curator']['accessions_to_remove'] = [
                {key: assessment[key] for key in ('accession', 'reason', 'confidence')}
                for assessment in publication.review.accession_assessments if assessment['decision'] == 'exclude']
        return result

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None


__all__ = ["AtlasDocumentAdapter"]
