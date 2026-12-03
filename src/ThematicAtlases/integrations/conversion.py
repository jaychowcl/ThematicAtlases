"""One MSC conversion, and one durable outcome, per requested study."""
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, replace
from functools import lru_cache
import hashlib
from importlib.metadata import version
import json
import os
import threading
from pathlib import Path
from uuid import uuid4
from ThematicAtlases.runtime.metadata_recovery import current_retry_scope, has_packages, metadata_work_state, METADATA_ACTIONABLE
from ThematicAtlases.runtime import conversion_scope
from ThematicAtlases.runtime.runner import runner_mode

from meta_standards_converter.converters import Converter, PreparationPolicy, RuntimeOptions
from meta_standards_converter.runtime_contracts import ResourceProfile, get_resource_profile
from meta_standards_converter.sources.contracts import request_metrics
from ThematicAtlases.miniml_boundary import canonicalize_miniml_packages, checkpoint_packages, checkpoint_payload
from ThematicAtlases.runtime.conversion_blocks import ABSENT, ConversionReceipt
from ThematicAtlases.runtime.conversion_records import SOURCE, materialized_records, package_header, projected_payload, references_enabled
from ThematicAtlases.runtime.checkpoint import CheckpointStore, is_retryable_error
from ThematicAtlases.runtime_contracts import safe_error_mapping
from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry

STAGE = "metadata_conversion"


@lru_cache(maxsize=1)
def conversion_identity():
    import meta_standards_converter
    root = Path(meta_standards_converter.__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return {"version": version("meta-standards-converter"), "source_sha256": digest.hexdigest()}


class MetadataConversionAdapter:
    def __init__(self, repository, *, converter=None, worker_factory=None, resource_profile="standard", enrichment="standard", required_sample_taxon=None):
        self.repository = repository
        self.required_sample_taxon = conversion_scope.policy_taxon(None, required_sample_taxon)
        self.converter = converter if converter is not None else Converter()
        self.worker_factory = worker_factory or (Converter if converter is None else None)
        self._worker_metrics = []
        self.profile = resource_profile if isinstance(resource_profile, ResourceProfile) else get_resource_profile(resource_profile)
        self.settings = {"out_type": "json", "enrichment": enrichment, "expand_studies": True,
                         "resource_profile": asdict(self.profile), "msc": conversion_identity()}
        self.input_hash = hashlib.sha256(json.dumps(self.settings, sort_keys=True).encode()).hexdigest()

    def metrics(self):
        return request_metrics(self.converter, *self._worker_metrics)

    def collect(self, records, store=None, *, cached_only=False):
        result = []
        project = isinstance(store, CheckpointStore)
        taxon = conversion_scope.policy_taxon(store, self.required_sample_taxon, initialize=not cached_only)
        repair_enabled = project and not cached_only and bool(store.get_meta('collection_evidence_policy'))
        def run(ordinal, record, converter, prepared=None):
            if repair_enabled:
                from ThematicAtlases.runtime.collection_repairs import step
                if "_atlas_prefetch_ordinal" in record:
                    step(store,self,converter)
                else:
                    study = self.repository + ':' + str(record.get('datalink_id') or '').strip().upper()
                    while step(store,self,converter,study=study):
                        pass
            if "_atlas_prefetch_ordinal" in record:
                record = dict(record)
                ordinal = record.pop("_atlas_prefetch_ordinal")
            return self._collect_study(ordinal, record, converter, store, cached_only, project, taxon, prepared)

        if (runner_mode() != "sequential" and os.getenv("TA_METADATA_WORKERS") == "2" and os.getenv("SCIENTIFIC_PROVIDER_SHARED_LIMITS") == "atlas"
                and self.worker_factory and project and not cached_only):
            from .study_scheduling import family_samples, ordered_studies, screened_studies
            workers = threading.local()
            instances = []
            def execute(ordinal, record, prepared=None):
                if prepared is not None:
                    try:
                        return run(ordinal, record, prepared[1], prepared)
                    finally:
                        self._worker_metrics.append(request_metrics(prepared[1]))
                if threading.current_thread() is owner:
                    return run(ordinal, record, self.converter)
                if not hasattr(workers, "converter"):
                    workers.converter = self.worker_factory()
                    instances.append(workers.converter)
                return run(ordinal, record, workers.converter)
            def size(record):
                key = f"{self.repository}:{str(record.get('datalink_id') or '').strip().upper()}"
                return family_samples(conversion_scope.decision_for(store, key, taxon))
            def prepare(ordinal, record):
                accession = str(record.get('datalink_id') or '').strip().upper()
                key = f'{self.repository}:{accession}'
                with store.item_lock(STAGE,key):
                    saved = store.get(STAGE,key,summary=True)
                    known = conversion_scope.decision_for(store,key,taxon)
                    if saved or conversion_scope.is_exclusion(known,taxon) or store.get_meta('geo_parse_source/'+accession):
                        return None, None
                    engine = self.worker_factory()
                    from meta_standards_converter.sources.geo import revalidate_geo_source
                    def remember(source):
                        store.set_meta('geo_parse_source/'+accession,dict(input_hash=self.input_hash,source=source))
                    with revalidate_geo_source(accession,None,remember):
                        decision, engine = engine.screen_sample_taxon(accession,taxon,resource_profile=self.profile)
                    conversion_scope.save_screen(store,key,record.get('_atlas_prefetch_ordinal',ordinal),decision,record)
                    return (decision,engine), family_samples(decision)
            owner = threading.current_thread()
            try:
                schedule = screened_studies(records, prepare, execute) if taxon else ordered_studies(records, execute, size)
                for projected in schedule:
                    result.extend(projected)
            finally:
                self._worker_metrics.extend(request_metrics(worker) for worker in instances)
        else:
            for ordinal, record in enumerate(records):
                result.extend(run(ordinal, record, self.converter))
        return result if not project or references_enabled(store) else materialized_records(result)

    def _collect_study(self, ordinal, record, converter, store, cached_only, project, taxon, prepared=None):
        result = []
        accession = str(record.get("datalink_id") or "").strip().upper()
        key = f"{self.repository}:{accession}"
        with ExitStack() as stack:
            if store is not None and not cached_only:
                stack.enter_context(store.item_lock(STAGE, key))
            bounded = store is not None and hasattr(store, "put_conversion")
            saved = None
            if store is not None:
                saved = store.get(STAGE, key, summary=True) if bounded else store.get(STAGE, key)
            decision = conversion_scope.decision_for(store, key, taxon)
            if conversion_scope.is_exclusion(decision, taxon):
                if not cached_only:
                    conversion_scope.save_screen(store, key, ordinal, decision, record)
                return result
            compatible = conversion_scope.compatible(store, key, saved, self.input_hash)
            scope = current_retry_scope(store)
            state = metadata_work_state(saved, compatible=compatible, key=key, scope=scope)
            if cached_only or state not in METADATA_ACTIONABLE:
                if compatible and project:
                    result.extend(self._project(record, store, saved))
                    return result
                if compatible and bounded:
                    saved = store.get(STAGE, key)
                result.extend(self.records(record, saved if compatible else None))
                return result
            from ThematicAtlases.workflows.collection_overlap import current
            overlap = current(store)
            if scope:
                scope.attempted.add(key)
            if state == 'provider_recovery' and saved.get('ena_origin') and project:
                from ThematicAtlases.runtime.ena_repairs import repair
                repair(store,key,saved,lambda request,runs: converter.retry_ena_file_report(
                    request,runs,resource_profile=self.profile))
                if overlap is not None:
                    overlap.notify(key)
                result.extend(self._project(record,store,store.get(STAGE,key,summary=True)))
                return result
            if state == 'provider_recovery' and project and has_packages(saved) and isinstance(store, CheckpointStore):
                from ThematicAtlases.runtime.preparation_repairs import repair
                if repair(store, key, saved, self, converter):
                    if overlap is not None:
                        overlap.notify(key)
                    result.extend(self._project(record,store,store.get(STAGE,key,summary=True)))
                    return result
            if self.repository == "geo" and hasattr(store, "set_meta"):
                from meta_standards_converter.sources.geo import revalidate_geo_source
                signature_key = "geo_parse_source/" + accession
                signature = store.get_meta(signature_key) or {}
                prior_hash = signature.get("input_hash")
                producer_verified = compatible and prior_hash == ((saved or {}).get("payload") or {}).get("input_hash")
                previous = (signature.get("source") if (prior_hash == self.input_hash or producer_verified)
                            and state != "manual_retry" else None)
                def remember(source):
                    store.set_meta(signature_key, {"input_hash": self.input_hash, "source": source})
                stack.enter_context(revalidate_geo_source(accession, previous, remember))
            trigger = {"provider_recovery": "provider_recovery", "manual_retry": "manual"}.get(state, "collection")
            previous = saved if compatible and has_packages(saved) else None
            if taxon:
                if (prepared is not None and saved is None and
                        decision.get('source_sha256')==prepared[0].get('source_sha256')):
                    decision, converter = prepared
                else:
                    if prepared is not None:
                        converter = self.worker_factory()
                    decision, converter = converter.screen_sample_taxon(accession, taxon, resource_profile=self.profile)
                conversion_scope.save_screen(store, key, ordinal, decision, record)
                if conversion_scope.is_exclusion(decision, taxon):
                    if overlap is not None:
                        overlap.notify(key)
                    return result
            saved = self._convert(record, accession, key, ordinal, store, previous, trigger, bounded, converter)
            if overlap is not None:
                overlap.notify(key)
            if project:
                result.extend(self._project(record, store, store.get(STAGE, key, summary=True)))
                return result
            if bounded:
                saved = store.get(STAGE, key)
            result.extend(self.records(record, saved))
        return result

    def _project(self, record, store, saved):
        source, payload, headers = projected_payload(store, saved)
        rows = self._records(record, {**saved, "payload": payload}, headers)
        for index, row in enumerate(rows):
            if saved and 'collection_evidence' in saved:
                evidence = saved['collection_evidence']
                row['collection_evidence'] = evidence
                if evidence['state'] != 'complete' and row.get('metadata_status') == 'available':
                    row['metadata_status'] = 'partial'
            row[SOURCE] = replace(source, index=index if headers else None)
        return rows

    def _convert(self, record, accession, key, ordinal, store, previous, trigger, bounded, converter):
        # Keep MSC's live object and serialized reader output in separate lifetimes.
        fields = checkpoint_payload([], checkpoint_version=1, input_hash=self.input_hash, settings=self.settings)
        packages = fields.pop("packages")
        outcome = failure = provenance = ABSENT
        error = None
        attempt = uuid4().hex
        try:
            from meta_standards_converter.provider_issues import file_report_recording
            from ThematicAtlases.runtime.ena_repairs import record_intent
            writer = (lambda request, study, sample, runs: record_intent(
                store,key,attempt,request,study,sample,runs)) if isinstance(store,CheckpointStore) else None
            with file_report_recording(writer):
                batch = converter.convert(
                    accession, out_type="json",
                    preparation=PreparationPolicy(enrichment=self.settings["enrichment"], expand_studies=True),
                    runtime=RuntimeOptions(resource_profile=self.profile),
                )
            if len(batch.items) != 1:
                raise ValueError("one study conversion must return exactly one input outcome")
            item = batch.items[0]
            success = (item.execution == "succeeded" and item.validation == "valid"
                       and (bool(item.payload) or item.completeness == "complete"))
            if success:
                packages = canonicalize_miniml_packages(item.payload or [])
                outcome = item
                status = "available" if packages else "no_data"
                provenance = {"accession": accession, "publications": [
                    {k: v for k, v in p.items() if k not in {"text", "full_text_links"}}
                    for p in record.get("publications", [])], "original_datalinks": record.get("original_datalinks", [])}
            else:
                error = item.error.to_dict() if item.error else {"error_type": "InvalidConversionOutcome", "retry_category": "terminal"}
                if previous is None and item.payload and item.validation == "valid":
                    packages = canonicalize_miniml_packages(item.payload)
                    outcome = item
                failure = item
                if item.retry_at is not None:
                    fields["next_retry_at"] = item.retry_at
        except Exception as exc:
            error = safe_error_mapping(exc, provider="meta_standards_converter", stage=STAGE,
                                       item_id=key, retryable=is_retryable_error(exc))
            failure = {"error": error}
            if getattr(exc, "retry_at", None) is not None:
                fields["next_retry_at"] = float(exc.retry_at)
        if error:
            status = "retryable_error" if error.get("retry_category") == "retryable" else "terminal_error"
            if (status == "retryable_error" and error.get("error_type") == "ParseError"
                    and key.startswith("geo:") and "next_retry_at" not in fields and store is not None):
                from datetime import datetime, timezone
                signature = store.get_meta("geo_parse_source/" + accession) if hasattr(store, "get_meta") else None
                if signature and signature.get("source"):
                    fields["geo_parse_source"] = signature["source"]
                from ThematicAtlases.runtime.metadata_recovery import retry_at
                prior = store.get(STAGE, key, summary=True) or {}
                fields["next_retry_at"] = retry_at({"key":key, "status":status, "error_type":"ParseError",
                    "last_attempt_at":datetime.now(timezone.utc).isoformat(), "attempt_count":prior.get("attempt_count",0)+1})
            if previous:
                retained = dict((store.get(STAGE, key) if bounded else previous)["payload"])
                packages = retained.pop("packages")
                outcome = retained.pop("outcome", ABSENT)
                provenance = retained.pop("provenance", ABSENT)
                retained.pop("last_failure", None)
                retained.pop("next_retry_at", None)
                fields = {**retained, **fields}
        fields.update(attempt_id=attempt, retry_trigger=trigger)
        status_fields = dict(error=json.dumps(error) if error else None,
                             error_type=error.get("error_type") if error else None,
                             failure_category=("transient" if status == "retryable_error" else "permanent") if error else None)
        if bounded:
            # A retained pre-index payload may still require canonicalization on read.
            index = {"storage_attempt": attempt} if isinstance(store, CheckpointStore) else {}
            if isinstance(store, CheckpointStore) and not (previous and error):
                index["package_headers"] = [package_header(package) for package in packages]
            store.put_conversion(key, ordinal, status, packages=packages, fields=fields, outcome=outcome,
                                 last_failure=failure, provenance=provenance,
                                 **index, **status_fields)
            return
        payload = {**fields, "packages": packages}
        for name, value in (("outcome", outcome), ("last_failure", failure), ("provenance", provenance)):
            if value is not ABSENT:
                payload[name] = value.to_dict() if hasattr(value, "to_dict") else value
        if store is not None:
            store.put(STAGE, key, ordinal, status, payload=payload, **status_fields)
        return {"status": status, "payload": payload, "error": error}

    def records(self, record, saved):
        """Attach current discovery provenance; it is never cached with metadata."""
        payload = (saved or {}).get("payload") or {}
        return self._records(record, saved, checkpoint_packages(payload) or [])

    def _records(self, record, saved, packages):
        payload = (saved or {}).get("payload") or {}
        base = {**record, "metadata_repository": self.repository, "metadata_source": "msc.convert"}
        if packages:
            partial = saved["status"] != "available" or payload.get("outcome", {}).get("completeness") != "complete"
            records = []
            for index, package in enumerate(packages):
                series = package.get("series") or {}
                identities = series.get("accession") or []
                if isinstance(identities, dict):
                    identities = [identities]
                accession = next((str(item.get("value")) for item in identities if isinstance(item, dict) and item.get("value")), series.get("iid") or record.get("datalink_id"))
                try:
                    repository = RepositoryCapabilityRegistry().for_accession(accession).repository_id
                except ValueError:
                    repository = self.repository
                # An accession identifies the study; verified fallback provenance
                # identifies the repository that actually supplied its metadata.
                metadata_repository = repository
                if any(r.get('kind') == 'source_fallback' and r.get('provider') == 'ena'
                       and r.get('metadata', {}).get('source') == 'ena'
                       for r in package.get('extensions', {}).get('insdc', {}).get('records', [])):
                    metadata_repository = 'ena'
                item = {**base, "datalink_id": accession, "accession_metadata": package,
                        "accession_repository": repository, "metadata_repository": metadata_repository,
                        "metadata_status": "partial" if partial else "available",
                        "metadata_conversion": ConversionReceipt(payload, saved, index)}
                if accession != record.get("datalink_id"):
                    item["source_datalink_id"] = record.get("datalink_id")
                records.append(item)
            return records
        state = (saved or {}).get("status")
        return [{**base, "accession_metadata": None,
                 "metadata_status": "unavailable" if state == "no_data" else "pending" if saved is None else "error",
                 "metadata_conversion": ConversionReceipt(payload, saved, None)}]
