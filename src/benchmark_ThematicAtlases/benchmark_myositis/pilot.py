"""Reproducible, bounded myositis pilot using the native Atlas workflows.

Commands deliberately separate discovery, metadata, independent reference
assessment, and review/harmonization. Reporting is a read-only projection of
saved evidence; it never constructs a provider-backed runtime.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
from pathlib import Path
from .measurement import ProcessTreeSample, _active_phase
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

THEME = """Human skeletal-muscle biopsy gene-expression datasets containing
identifiable sporadic inclusion body myositis (IBM) samples. Include bulk RNA-seq,
gene-expression microarrays, single-cell RNA-seq and single-nucleus RNA-seq.
Mixed inflammatory-myopathy cohorts qualify when IBM samples are identifiable;
retain healthy and disease comparators in the same dataset. Exclude blood-only
studies, cultured-cell-only experiments, animal-only studies, hereditary
inclusion-body myopathies, and miRNA-only or immune-repertoire-only assays.
Judge the actual profiled samples using supplied publication and accession-keyed
metadata evidence. Background mentions and accession names alone are insufficient.
Return unsure when assay, tissue or IBM cohort eligibility is not established.
Do not transfer evidence across accessions without an explicit cohort link.
"""
PACKAGES = {
    "ThematicAtlases": "ThematicAtlases",
    "agentic-curator": "agentic_curator",
    "meta-standards-converter": "meta_standards_converter",
}
HARMONIZATION_OPTIONS = {"ols_lookup": False, "ols_lookup_judge": False}


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, default=str) + "\n")
    temporary.replace(path)


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def ncbi_identity():
    """Record effective application identity without persisting the API key."""
    from meta_standards_converter.helpers.request_helper import NCBIApplicationIdentity, DEFAULT_NCBI_EMAIL
    conversion = NCBIApplicationIdentity()
    discovery = NCBIApplicationIdentity(tool=os.environ.get('NCBI_TOOL', 'ThematicAtlases'),
        email=os.environ.get('NCBI_EMAIL', DEFAULT_NCBI_EMAIL))
    return {name: {'tool': identity.tool, 'email': identity.email,
                   'api_key_configured': bool(identity.api_key)}
            for name, identity in [('discovery', discovery), ('conversion', conversion)]}


def runtime_identity():
    packages = {}
    for distribution, module in PACKAGES.items():
        origin = Path(importlib.util.find_spec(module).origin).resolve()
        package = origin.parent
        repo = package.parent.parent
        source = repo / 'src'
        hashes = {str(p.relative_to(source)): digest(p)
                  for p in sorted(source.rglob('*')) if p.is_file()
                  and '__pycache__' not in p.parts and p.suffix != '.pyc'
                  and not any(part.endswith('.egg-info') for part in p.parts)}
        dirty = subprocess.check_output(['git', '-C', str(repo), 'ls-files', '-m', '-o', '--exclude-standard', '-z'], text=True).split('\0')
        packages[distribution] = {
            "version": importlib.metadata.version(distribution),
            "origin": str(origin), "source_hashes": hashes,
            "dirty_file_hashes": {name:digest(repo/name) if (repo/name).is_file() else None for name in sorted(set(filter(None,dirty)))},
            "git_revision": subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip(),
            "git_status": subprocess.check_output(
                ["git", "-C", str(repo), "status", "--porcelain"], text=True),
        }
    dependencies = []
    for distribution in importlib.metadata.distributions():
        dependencies.append({"name": distribution.metadata["Name"], "version": distribution.version,
            "metadata_path": str(getattr(distribution, '_path', distribution.locate_file(''))),
            "requires_python": distribution.metadata.get("Requires-Python"),
            "requires_dist": sorted(distribution.requires or []),
            "direct_url": json.loads(distribution.read_text('direct_url.json') or 'null')})
    require_consistent_distributions(dependencies)
    return {"python": sys.version, "executable": sys.executable, "packages": packages,
            "dependencies": sorted(dependencies, key=lambda d: (d['name'].lower(), d['version'], d['metadata_path']))}


def require_consistent_distributions(rows):
    seen = {}
    for row in rows:
        name = row['name'].lower().replace('_','-').replace('.','-')
        identity = (row['version'], tuple(sorted(row.get('requires_dist') or [])))
        if name in seen and identity != seen[name]:
            raise ValueError(f'conflicting distribution metadata: {name}')
        seen[name] = identity


def require_runtime(expected, observed):
    # A fixed-revision baseline cannot resume with a different source revision.
    for key in ("python", "executable"):
        if expected[key] != observed[key]:
            raise ValueError(f"runtime mismatch: {key}")
    if "dependencies" in expected and expected["dependencies"] != observed.get("dependencies"):
        raise ValueError("runtime mismatch: dependencies")
    for name, item in expected["packages"].items():
        current = observed["packages"][name]
        for key in ("version", "origin", "source_hashes", "git_revision"):
            if key not in item:
                continue
            if item[key] != current[key]:
                raise ValueError(f"runtime mismatch: {name} {key}")


def target_inventory(records):
    from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry
    registry = RepositoryCapabilityRegistry()
    supported, unsupported = {}, []
    for record in records:
        identity = registry.review_identity(record.get("datalink_id"))
        if identity is None:
            unsupported.append(record.get("datalink_id"))
            continue
        supported.setdefault(identity, []).append(record)
    return {"count": len(supported), "accessions": sorted(supported),
            "duplicate_records": {key: len(rows) for key, rows in supported.items() if len(rows) > 1},
            "unsupported": sorted(set(filter(None, unsupported)))}


class WorkloadPause(ValueError):
    """A preserved inventory exceeds the explicitly configured pilot workload."""


def require_small(inventory):
    if not 1 <= inventory["count"] <= 49:
        raise WorkloadPause(f"pilot gate: {inventory['count']} review targets; require 1–49; no truncation")


def require_sample_volume(inventory):
    if inventory['sample_rows'] > 6437:
        raise WorkloadPause(f"pilot gate: {inventory['sample_rows']} sample rows; maximum 6437; no truncation")


def save_workload_inventory(root, phase, records):
    targets, samples = target_inventory(records), sample_inventory(records)
    write_json(Path(root) / f'{phase}-inventory.json', targets)
    write_json(Path(root) / f'{phase}-sample-inventory.json', samples)
    require_small(targets)
    require_sample_volume(samples)
    return targets


def require_references(references, inventory):
    if references.get("reference_type") != "agent-reviewed, not expert gold standard":
        raise ValueError("reference provenance must identify agent review")
    rows = references.get("assessments", [])
    identifiers = [row["accession"] for row in rows]
    if sorted(identifiers) != inventory["accessions"]:
        raise ValueError("references must cover each candidate exactly once")
    for row in rows:
        if row.get("label") not in {"relevant", "not_relevant", "unsure"}:
            raise ValueError("invalid reference label")
        if not row.get("evidence") or not row.get("rationale"):
            raise ValueError("reference requires evidence and rationale")


def require_review_ready(root):
    root = Path(root)
    inventory = save_workload_inventory(root, 'review-gate', views_for(root).metadata())
    require_references(read_json(root / "references.json"), inventory)
    expected = {"sha256": digest(root / "references.json"), "accessions": inventory["accessions"]}
    if read_json(root / "reference_seal.json") != expected:
        raise ValueError("sealed references changed")


def require_quiescent_snapshot(source):
    # SQLite may retain a zero-byte WAL after a read-only connection. Only a
    # nonempty WAL can contain frames absent from the copied main database.
    if any(path.stat().st_size for path in (Path(source) / "sqlite").glob("*-wal")):
        raise ValueError("source has uncommitted WAL data; use a consistent backup")


def trace_directory(root):
    manifests = list((Path(root) / "runs").glob("*/00_run_manifest.json"))
    if len(manifests) != 1:
        raise ValueError("expected exactly one fresh pilot trace")
    return manifests[0].parent


def views_for(root):
    from ThematicAtlases.runtime.views import CheckpointViews
    return CheckpointViews.from_directory(trace_directory(root))


@contextmanager
def measured(root, phase):
    start, cpu = time.monotonic(), time.process_time()
    sampler = ProcessTreeSample()
    outcome = {"phase": phase, "started_at": time.time(), "pid": os.getpid(),
               'parent_phase': _active_phase.get()}
    token = _active_phase.set(phase)
    sampler.start()
    try:
        yield
        outcome["execution"] = "succeeded"
    except BaseException as error:
        outcome.update(execution="paused" if isinstance(error, WorkloadPause) else "interrupted" if not isinstance(error, Exception) else "failed",
                       error_type=type(error).__name__)
        raise
    finally:
        outcome.update(wall_seconds=time.monotonic() - start,
                       cpu_seconds=time.process_time() - cpu, completed_at=time.time(), **sampler.finish())
        _active_phase.reset(token)
        write_json(Path(root) / "measurements" / f"{phase}-{time.time_ns()}.json", outcome)


def cache_only_store_class():
    from agentic_curator.ontology.store import OntoStore

    class CachedOntoStore(OntoStore):
        def get_cached_response(self, provider, operation, parameters, **kwargs):
            result = super().get_cached_response(provider, operation, parameters, **kwargs)
            log = getattr(self, "benchmark_cache_log", None)
            if log is not None:
                with log.open("a") as stream:
                    stream.write(json.dumps({"provider": provider, "operation": operation,
                                             "hit": result is not None}, sort_keys=True) + "\n")
            return result

        def download(self, name):
            raise RuntimeError(f"cache-only pilot forbids ontology download: {name}")

        def _download_to_path(self, name, target):
            raise RuntimeError(f"cache-only pilot forbids ontology download: {name}")

        def index_framework(self, ontology_id, force=False):
            if force or self.local_index_status(ontology_id) != "ready":
                raise RuntimeError(f"cache-only pilot requires prepared lexical index: {ontology_id}")
            return self.sqlite_path

        def build_rag_index(self, ontology_id, *args, **kwargs):
            path = self.complete_index_path(ontology_id)
            if path is None:
                raise RuntimeError(f"cache-only pilot requires prepared semantic index: {ontology_id}")
            return path

        def _ensure_fts_framework(self, ontology_id):
            if ontology_id not in getattr(self, '_benchmark_verified_fts', set()):
                raise RuntimeError(f'cache-only pilot requires prepared full-text index: {ontology_id}')
    return CachedOntoStore


def require_full_text_indexes(store):
    """Verify complete prepared FTS coverage; never trigger AC's lazy builder."""
    with sqlite3.connect(f'file:{store.sqlite_path}?mode=ro', uri=True) as connection:
        terms = dict(connection.execute('SELECT ontology_id, COUNT(*) FROM terms GROUP BY ontology_id'))
        indexed = dict(connection.execute('SELECT ontology_id, COUNT(*) FROM term_search GROUP BY ontology_id'))
    for name in store.ontology_frameworks:
        if terms.get(name, 0) < 1 or indexed.get(name) != terms[name]:
            raise RuntimeError(f'cache-only pilot requires compatible full-text index: {name}')
    store._benchmark_verified_fts = set(store.ontology_frameworks)
    return {name:indexed[name] for name in sorted(store.ontology_frameworks)}


def make_store(root, models):
    from agentic_curator.llm.gemini_embeddings import GeminiEmbeddingProvider
    class RecordedEmbeddings(GeminiEmbeddingProvider):
        def embed_documents(self, texts):
            raise RuntimeError("cache-only pilot forbids document embedding builds")

        def embed_query(self, text):
            start = time.monotonic()
            record = {"model": self.model, "dimensions": self.dimensions,
                      "query_sha256": hashlib.sha256(text.encode()).hexdigest()}
            offset = len(self.last_request_traces)
            try:
                result = super().embed_query(text)
                record["execution"] = "succeeded"
                return result
            except BaseException as error:
                record.update(execution="failed", error_type=type(error).__name__)
                raise
            finally:
                record.update(wall_seconds=time.monotonic() - start,
                              request_traces=self.last_request_traces[offset:],
                              reported_usage=getattr(self, "last_reported_usage", [])[offset:])
                write_json(Path(root) / "embedding_calls" / f"{time.time_ns()}.json", record)
    cls = cache_only_store_class()
    frameworks = {}
    for item in read_json(Path(root) / "ontology_sources.json"):
        name = item["ontology_id"]
        frameworks[name] = {**cls.DEFAULT_ONTOLOGY_FRAMEWORKS.get(name, {"title": name.upper()}),
                            "url": item["source_url"], "owl_path": item["json_path"],
                            "expected_sha256": item["source_sha256"]}
    store = cls(storage_dir=Path(root) / "ontostore", ontology_frameworks=frameworks,
                embedding_provider=RecordedEmbeddings(**models["embedding"]),
                resource_profile="standard")
    store.benchmark_cache_log = Path(root) / "ontology_cache_calls.jsonl"
    store.protect_frameworks(tuple(frameworks))
    store.install_field_catalogue(store.DEFAULT_FIELDS)
    if set(store.ontology_frameworks) != set(frameworks):
        raise ValueError("unexpected ontology framework")
    readiness = {}
    full_text_counts = require_full_text_indexes(store)
    for name in frameworks:
        path = store.complete_index_path(name)
        if store.local_index_status(name) != "ready" or path is None:
            raise RuntimeError(f"missing or incompatible prepared index: {name}")
        readiness[name] = {**store.index_details(name, path), 'full_text_index_rows':full_text_counts[name]}
    return store, readiness


def prepare(root, source, model_config):
    """Rebase an independent pre-copied snapshot; never write the source store."""
    root, source = Path(root).resolve(), Path(source).resolve()
    destination = root / "ontostore"
    if (root / "configuration.json").exists():
        raise ValueError("pilot already prepared")
    if destination == source or source in destination.parents:
        raise ValueError("snapshot must be separate from its source")
    source_db, target_db = source / "sqlite/ontologies.sqlite3", destination / "sqlite/ontologies.sqlite3"
    if source_db.stat().st_ino == target_db.stat().st_ino:
        raise ValueError("hardlinked database is forbidden")
    require_quiescent_snapshot(source)
    before = digest(source_db)
    if digest(target_db) != before:
        raise ValueError("snapshot database does not match source")
    inventory = {str(p.relative_to(source)): {"size": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns, 'sha256':digest(p)}
                 for p in source.rglob("*") if p.is_file()}
    for relative, item in inventory.items():
        copied = destination / relative
        if copied.stat().st_ino == (source / relative).stat().st_ino:
            raise ValueError(f"hardlink forbidden: {relative}")
        if copied.stat().st_size != item["size"]:
            raise ValueError(f"incomplete copy: {relative}")
        if digest(copied) != item['sha256']:
            raise ValueError(f"snapshot content mismatch: {relative}")
    def relocate(value):
        if value and str(value).startswith(str(source) + "/"):
            return str(destination) + str(value)[len(str(source)):]
        return value
    connection = sqlite3.connect(target_db)
    connection.row_factory = sqlite3.Row
    frameworks = [dict(row) for row in connection.execute("SELECT * FROM frameworks WHERE ontology_id != 'gsk'")]
    for table, columns in {"frameworks": ["json_path"], "rag_frameworks": ["source_path", "index_path"],
                           "rag_build_checkpoints": ["source_path", "work_dir"]}.items():
        for column in columns:
            for row in connection.execute(f'SELECT rowid, "{column}" FROM "{table}"').fetchall():
                connection.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?', (relocate(row[1]), row[0]))
    external_rows = connection.execute("SELECT COUNT(*) FROM external_response_cache").fetchone()[0]
    connection.execute("DELETE FROM external_response_cache")
    connection.execute("DELETE FROM field_aliases")
    connection.execute("DELETE FROM field_registry")
    connection.commit()
    assert [row[0] for row in connection.execute("PRAGMA quick_check")] == ["ok"]
    connection.close()
    for path in (destination / "vectors").glob("*.rag.json"):
        manifest = read_json(path)
        for shard in manifest["shards"]:
            shard["path"] = relocate(shard["path"])
            if not Path(shard["path"]).is_file():
                raise ValueError("missing semantic shard")
        write_json(path, manifest)
    write_json(root / "ontology_sources.json", [{**row, "json_path": relocate(row["json_path"])} for row in frameworks])
    model_input = read_json(model_config)
    models = model_input['models']
    from agentic_curator.llm.gemini_enterprise import GeminiEnterprisePlatform
    generation = models['generation']
    platform = GeminiEnterprisePlatform(**generation)
    generation['config'] = platform.config_template
    health = subprocess.run([sys.executable, '-m', 'pip', 'check'], capture_output=True, text=True)
    write_json(root / 'dependency_health.json', {'returncode':health.returncode, 'stdout':health.stdout, 'stderr':health.stderr})
    if health.returncode:
        raise ValueError('dependency preflight failed; see dependency_health.json')
    with measured(root, "cache-preparation"):
        store, readiness = make_store(root, models)
    assert digest(source_db) == before, "source database changed"
    write_json(root / "cache_prepared.json", {"source": str(source), "destination": str(destination),
               "source_sqlite_sha256": before, "source_inventory": inventory, "independent_copy": True,
               "external_response_rows_cleared_in_copy": external_rows, "indexes": readiness,
               "frameworks": sorted(store.ontology_frameworks), "private_framework_excluded": "gsk"})
    configuration = {"theme": THEME, "models": models, "runtime": runtime_identity(),
                     "resource_profile": "standard", "harmonization_workers": 1,
                     "harmonization_options": HARMONIZATION_OPTIONS,
                     "runner_sha256": digest(__file__), "maximum_review_targets": 49, "maximum_sample_rows": 6437,
                     "saved_queries": model_input.get('queries'),
                     "ncbi_identity": ncbi_identity()}
    write_json(root / "configuration.json", configuration)


def make_llm(root, models):
    from agentic_curator.llm import LLM

    class RecordedLLM(LLM):
        def generate_response_with_metadata(self, prompt, **kwargs):
            self.last_request_trace = {}
            record = {"call_name": kwargs.get("call_name"), "prompt": prompt, "options": kwargs,
                      "phase": _active_phase.get(), "run_id": trace_directory(root).name,
                      "started_at": time.time(), "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
            started = time.monotonic()
            try:
                response = super().generate_response_with_metadata(prompt, **kwargs)
                record["response"] = {k: v for k, v in response.items() if k != "raw_response"}
                raw = response.get("raw_response")
                record["raw_response"] = raw.model_dump(mode="json", exclude_none=True) if hasattr(raw, "model_dump") else None
                record["execution"] = "succeeded"
                return response
            except BaseException as error:
                record.update(execution="failed", error_type=type(error).__name__)
                raise
            finally:
                record.update(wall_seconds=time.monotonic() - started, request_trace=self.last_request_trace)
                try:
                    write_json(Path(root) / "model_calls" / f"{time.time_ns()}-{uuid.uuid4().hex}.json", record)
                except Exception:
                    logging.getLogger(__name__).exception("Model evidence recording failed")
    return RecordedLLM(**models["generation"])


class EventRecorder(logging.Handler):
    """Capture the existing sanitized operational envelope without intercepting HTTP."""
    def __init__(self, path):
        super().__init__(logging.DEBUG)
        self.path = Path(path)

    def emit(self, record):
        event = getattr(record, "msc_event", None)
        if event is None:
            try:
                parsed = json.loads(record.getMessage())
                event = parsed if isinstance(parsed, dict) and parsed.get('event_type') and parsed.get('repository') else None
            except (ValueError, TypeError):
                pass
        if event is not None:
            with self.path.open("a") as stream:
                stream.write(json.dumps(event, sort_keys=True) + "\n")


def make_atlas(root, config):
    from agentic_curator import QueryGenerator, ThematicReviewer, OntologyHarmonizer
    from ThematicAtlases.bootstrap import AtlasRuntimeFactory
    from ThematicAtlases.harmonizer import AtlasHarmonizer
    from ThematicAtlases.infrastructure import RequestPolicy
    from ThematicAtlases.integrations.europe_pmc import EuropePMCWrapper
    from ThematicAtlases.wrappers.pubmed_gds import PubMedGDSLinkGraphWrapper
    class RecordedRequestPolicy(RequestPolicy):
        def get(self, url, **kwargs):
            started = time.monotonic()
            before = (self.provider_attempts, self.retry_count, self.rate_wait_seconds)
            result = {"host": urlsplit(url).hostname, "path": urlsplit(url).path}
            try:
                response = super().get(url, **kwargs)
                result["status_code"] = response.status_code
                return response
            except BaseException as error:
                result["error_type"] = type(error).__name__
                raise
            finally:
                result.update(wall_seconds=time.monotonic() - started,
                    provider_attempts=self.provider_attempts - before[0],
                    retry_count=self.retry_count - before[1], rate_wait_seconds=self.rate_wait_seconds - before[2])
                write_json(Path(root) / "http_calls" / f"{time.time_ns()}-{uuid.uuid4().hex}.json", result)
    def epmc_factory():
        identity = config.get('ncbi_identity', ncbi_identity())['discovery']
        return EuropePMCWrapper(request_policy=RecordedRequestPolicy(name="EuropePMC",
            retry_statuses={403, 429, 500, 502, 503, 504}),
            link_graph_provider=PubMedGDSLinkGraphWrapper(tool=identity['tool'], email=identity['email'],
                request_policy=RecordedRequestPolicy(name="PubMedGDS")))
    llm = make_llm(root, config["models"])
    def build_harmonizer():
        store, _ = make_store(root, config["models"])
        return OntologyHarmonizer(ontostore=store, llm=llm, egress_classification="public")
    def build_reviewer(**kwargs):
        # Native resume can retry upstream metadata. Recheck at the public
        # reviewer factory boundary, before criteria or review model calls.
        require_review_ready(root)
        return ThematicReviewer(llm=llm, egress_classification="public", **kwargs)
    factory = AtlasRuntimeFactory(resource_profile="standard", metadata_repositories=["geo", "arrayexpress"],
        epmc_wrapper_factory=epmc_factory,
        reviewer_factory=build_reviewer)
    return factory.build_atlas(
        metadata={"atlas_id": "sporadic-inclusion-body-myositis-reference", "title": "Human skeletal-muscle inclusion body myositis transcriptomics", "description": THEME},
        query_generator=QueryGenerator(llm=llm, egress_classification="public"),
        harmonizer=AtlasHarmonizer(ontology_harmonizer_factory=build_harmonizer, max_workers=1),
        runtime_provenance=config, debug_snapshots=True)


def run_phase(root, phase):
    log = logging.getLogger(__name__)
    log.info('benchmark phase=%s state=started', phase)
    try:
        with measured(root, f'{phase}-invocation'):
            result = _run_phase(root, phase)
    except WorkloadPause:
        log.info('benchmark phase=%s state=paused', phase)
        raise
    except BaseException as error:
        state = 'failed' if isinstance(error, Exception) else 'interrupted'
        log.info('benchmark phase=%s state=%s error_type=%s', phase, state, type(error).__name__)
        raise
    log.info('benchmark phase=%s state=completed', phase)
    return result


def _run_phase(root, phase):
    root = Path(root).resolve()
    config = read_json(root / "configuration.json")
    observed = runtime_identity()
    require_runtime(config["runtime"], observed)
    if config.get("runner_sha256", digest(__file__)) != digest(__file__):
        raise ValueError("runtime mismatch: benchmark runner")
    write_json(root / "invocations" / f"{time.time_ns()}-{phase}.json",
               {"phase": phase, "runtime": observed, "runner_sha256": digest(__file__), "pid": os.getpid()})
    if phase != "discovery":
        views = views_for(root)
        inventory = save_workload_inventory(root, f"{phase}-entry", views.metadata() if phase == "complete" else views.discovery())
    if phase == "complete":
        references = read_json(root / "references.json")
        require_references(references, inventory)
        if views.store.items("thematic_review") and not (root / "reference_seal.json").exists():
            raise ValueError("references cannot first be sealed after review has begun")
        seal = {"sha256": digest(root / "references.json"), "accessions": inventory["accessions"]}
        if (root / "reference_seal.json").exists() and read_json(root / "reference_seal.json") != seal:
            raise ValueError("sealed references changed")
        write_json(root / "reference_seal.json", seal)
    atlas = make_atlas(root, config)
    try:
        with measured(root, phase):
            if phase == "discovery":
                if list((root / "runs").glob("*/00_run_manifest.json")):
                    raise ValueError("existing discovery trace; use resume instead of restarting")
                atlas.create_atlas(theme=THEME, query=config.get("saved_queries"), out=str(root / "atlas.json"), generate_queries=not bool(config.get("saved_queries")),
                    max_generated_queries=1, metadata_repositories=["geo", "arrayexpress"],
                    collect_metadata=True, scrape_fulltext_accessions=True, thematic_review=True,
                    review_filter="not_relevant", prune_accessions=True, review_before_metadata=False,
                    dev_trace=True, dev_out_dir=str(root / "runs"), stop_after="accession-graph",
                    harmonization_options=HARMONIZATION_OPTIONS,
                    harmonization_details_out=str(root / "harmonization_details.json"),
                    unsupported_accessions_out=str(root / "unsupported_accessions.json"))
            elif phase == "metadata":
                atlas.resume(dev_out_dir=str(root / "runs"), run_id=trace_directory(root).name,
                             stop_after="metadata")
            else:
                with measured(root, "review"):
                    atlas.resume(dev_out_dir=str(root / "runs"), run_id=trace_directory(root).name,
                                 stop_after="review")
                with measured(root, "harmonization-and-publication"):
                    atlas.resume(dev_out_dir=str(root / "runs"), run_id=trace_directory(root).name)
    except BaseException as error:
        write_json(root / f"{phase}-failure.json", {"type": type(error).__name__, "message": str(error)})
        raise
    views = views_for(root)
    records = views.discovery() if phase == "discovery" else views.metadata()
    inventory = target_inventory(records)
    write_json(root / f"{phase}-inventory.json", inventory)
    write_json(root / f"{phase}-evidence.json", {"records": records, "queries": views.resolved_queries(),
                                               "publications": views.publications()})
    save_workload_inventory(root, phase, records)
    if phase == "complete":
        from ThematicAtlases.domain import AtlasDocument
        document = AtlasDocument.load(root / "atlas.json")
        document.validate()
        mapping = document.to_mapping()
        write_json(root / "completion-envelope.json", {"atlas": mapping["atlas"], "run": mapping["run"]})
        write_json(root / "completion.json", {"validated": True, "atlas_sha256": digest(root / "atlas.json")})


def reconstruct_atlas(root):
    """Replay publication from frozen live inputs, checkpoints, and run identity."""
    from ThematicAtlases.publication.documents import AtlasDocumentService
    from ThematicAtlases.domain import RunStatus
    envelope = read_json(Path(root) / "completion-envelope.json")
    run = envelope["run"]
    views = views_for(root)
    # Native resumed publication assembles its live result with details from the
    # default checkpoint projection. Replaying that same boundary requires both:
    # metadata re-projection can differ from the frozen live harmonization input.
    _, details = views.harmonization()
    frozen_input = read_json(trace_directory(root) / "02_reviewed_datasets.json")
    records, _ = views.harmonization(datasets=frozen_input)
    config = run["config"]
    return AtlasDocumentService().assemble(records, atlas_metadata=envelope["atlas"],
        run_id=run["run_id"], created_at=run["created_at"], theme=envelope["atlas"]["theme"],
        config={**config["options"], "queries": config["queries"],
                "metadata_repositories": config["metadata_repositories"]},
        run_status=RunStatus(run["status"]), harmonization_details=details).to_mapping()


def review_assessments(items):
    """Keep invalid/failed decisions separate from biological negative labels."""
    labels = {}
    def visit(value):
        if isinstance(value, dict):
            accession = value.get("accession") or value.get("datalink_id")
            judgement = value.get("judgement") or value.get("decision")
            if accession and judgement in {"relevant", "not_relevant", "unsure", "qualifies", "exclude", "uncertain"}:
                labels.setdefault(accession, set()).add({"qualifies": "relevant", "exclude": "not_relevant", "uncertain": "unsure"}.get(judgement, judgement))
            for child in value.values(): visit(child)
        elif isinstance(value, list):
            for child in value: visit(child)
    for item in items:
        if item["status"] == "available":
            payload = item.get("payload") or {}
            visit((payload.get("review") or payload).get("accession_assessments", []))
    return {key: sorted(values) for key, values in sorted(labels.items())}


def sample_inventory(records):
    from ThematicAtlases.publication.summary import metadata_packages, sample_identity
    counts, all_ids, occurrences = {}, set(), Counter()
    for record in records:
        samples = []
        for package in metadata_packages(record.get('accession_metadata')):
            rows = package.get('sample') or []
            if isinstance(rows, dict):
                rows = [rows]
            samples.extend((sample, package) for sample in rows if isinstance(sample, dict))
        identifiers = [identity for sample, package in samples
                       if (identity := sample_identity(sample, record, package=package))]
        missing = sum(not str(sample.get('iid') or '').strip() for sample, _ in samples)
        # The empty key is an unattributed reporting bucket, not a study ID.
        accession = record.get('datalink_id') or ''
        row = counts.setdefault(accession, {'rows': 0, 'distinct_identifiers': 0,
            'missing_identifiers': 0, 'unresolved_identities': 0, 'identifiers': []})
        row['rows'] += len(samples)
        row['missing_identifiers'] += missing
        row['unresolved_identities'] += len(samples)-missing-len(identifiers)
        row['identifiers'] = sorted(set(row['identifiers']) | set(identifiers))
        row['distinct_identifiers'] = len(row['identifiers'])
        all_ids.update(identifiers)
    for row in counts.values():
        occurrences.update(row['identifiers'])
    return {'by_accession': counts, 'sample_rows': sum(row['rows'] for row in counts.values()),
            'rows_without_sample_identifier': sum(row['missing_identifiers'] for row in counts.values()),
            'rows_with_unresolved_sample_identity': sum(row['unresolved_identities'] for row in counts.values()),
            'distinct_sample_identifiers': len(all_ids),
            'identifiers_shared_between_accessions': sum(n > 1 for n in occurrences.values()),
            'sample_identifier_overlap': {key: n for key,n in sorted(occurrences.items()) if n>1},
            'biological_donors': None, 'unsupported_sample_eligibility': None,
            'unit': 'global repository accession or study-qualified local sample identifier, not independently verified biological donor'}


def relationship_inventory(records):
    """Expose repository relations without inferring independent cohorts."""
    edges, mirrors = set(), set()
    accessions = set(target_inventory(records)["accessions"])
    for accession in accessions:
        if accession.startswith("E-GEOD-"):
            mirrors.add((accession, "GSE" + accession.removeprefix("E-GEOD-")))
    for record in records:
        packages = record.get("accession_metadata") or []
        if isinstance(packages, dict):
            packages = [packages]
        for package in packages:
            series = package.get("series") or {}
            for relation in series.get("relation", []):
                kind, target = relation.get("type"), relation.get("target")
                if kind in {"SubSeries of", "SuperSeries of"} and target:
                    edges.add((series.get("iid") or record["datalink_id"], kind, target))
    return {"geo_mirrors": [{"mirror": a, "geo": b, "both_present": b in accessions}
                             for a, b in sorted(mirrors)],
            "series_relationships": [{"source": a, "relation": b, "target": c}
                                      for a, b, c in sorted(edges)],
            "independent_cohorts": None, "biological_donors": None}


def repository_coverage(records):
    from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry
    registry = RepositoryCapabilityRegistry()
    result = {}
    for accession in target_inventory(records)["accessions"]:
        capability = registry.for_accession(accession)
        row = result.setdefault(capability.repository_id, {
            "provider": capability.provider, "accessions": []})
        row["accessions"].append(accession)
    return {key: {**row, "count": len(row["accessions"])} for key, row in sorted(result.items())}


def harmonization_outcomes(details):
    return [{"accession": item["datalink_id"], "run_status": item.get("run_status"),
             "status": item.get("status"), "error": item.get("error"),
             "review_required": item.get("review_required"),
             "pending_review_count": len(item.get("pending_review") or []),
             "target_count": len(item.get("harmonization_targets") or []),
             "matched_target_count": sum(target.get("ontology_match") is True
                 for target in item.get("harmonization_targets") or []),
             "skipped_target_count": sum(target.get("harmonization_status") == "skipped"
                 for target in item.get("harmonization_targets") or []),
             "unmatched_target_count": sum(target.get("ontology_match") is False and target.get("harmonization_status") != "skipped"
                 for target in item.get("harmonization_targets") or []),
             "unscored_target_count": sum(not isinstance(target.get("ontology_match"), bool) and target.get("harmonization_status") != "skipped"
                 for target in item.get("harmonization_targets") or [])}
            for item in sorted(details, key=lambda item: item["datalink_id"])]


def published_target_inventory(atlas, details):
    """Groups, source occurrences and native targets are different counting units."""
    by_accession = {item['datalink_id']: item for item in details}
    rows = []
    for item in sorted((atlas or {}).get('datasets', []), key=lambda d: d['dataset_id']):
        targets = by_accession.get(item['dataset_id'], {}).get('harmonization_targets') or []
        occurrences = sum(len(t['occurrences']) if isinstance(t.get('occurrences'), list) and t['occurrences'] else 1 for t in targets)
        native = len((item.get('harmonization') or {}).get('targets') or [])
        unresolved = sum(d.get('code') == 'harmonization_projection_unresolved' for d in item.get('diagnostics', []))
        rows.append({'accession':item['dataset_id'], 'native_target_count':native,
            'detail_target_count':len(targets), 'detail_occurrence_count':occurrences,
            'unresolved_occurrence_count':unresolved, 'reconciled':native+unresolved==occurrences})
    return rows


def conversion_statistics(item):
    payload = item.get('payload') or {}
    outcome = payload.get('outcome') or payload.get('last_failure') or {}
    accession = (payload.get('provenance') or {}).get('accession') or outcome.get('source') or item['key'].partition(':')[2]
    samples = sample_inventory([{'datalink_id':accession, 'accession_metadata':payload.get('packages') or []}])
    return {'key':item['key'], 'checkpoint_status':item['status'], 'accession':accession,
        'provider':outcome.get('provider'), 'execution':outcome.get('execution'),
        'completeness':outcome.get('completeness'), 'validation':outcome.get('validation'),
        'last_failure':payload.get('last_failure'), 'metrics':outcome.get('metrics'),
        'sample_rows':samples['sample_rows'], 'distinct_sample_identifiers':samples['distinct_sample_identifiers'],
        'rows_without_sample_identifier':samples['rows_without_sample_identifier'],
        'sample_identifiers':samples['by_accession'][accession]['identifiers'],
        'diagnostic_codes':dict(Counter(d.get('code','unknown') for d in outcome.get('diagnostics',[])))}


def publication_text_coverage(items):
    sources, coverage, statuses = Counter(), Counter(), Counter()
    for item in items:
        publication = (item.get('payload') or {}).get('publication') or {}
        source = publication.get('text_source', 'unknown')
        status = publication.get('full_text_status', 'unknown')
        sources[source] += 1
        statuses[status] += 1
        category = ('full_text' if status == 'available' and source in {'fullTextXML', 'preprintJATSXML'}
                    else 'abstract_only' if source == 'abstractText'
                    else 'unavailable' if source == 'none' else 'unknown')
        coverage[category] += 1
    return {'coverage':dict(sorted(coverage.items())), 'text_sources':dict(sorted(sources.items())),
            'full_text_statuses':dict(sorted(statuses.items())), 'checkpoint_count':len(items),
            'scope':'publication-text checkpoints only; publications without checkpoints were not observed here'}


def build_report(root):
    root = Path(root)
    views = views_for(root)
    items = {stage: views.store.items(stage) for stage in ("search_pages", "datalinks", "publication_text", "metadata_conversion", "thematic_review", "harmonization")}
    discovery = views.discovery()
    metadata = views.metadata(accessions=discovery)
    review = views.review(accessions=metadata)
    predicted = review_assessments(items["thematic_review"])
    references = read_json(root / "references.json") if (root / "references.json").exists() else {"assessments": []}
    comparisons = []
    decisive = {'relevant', 'not_relevant'}
    for row in references['assessments']:
        observed = predicted.get(row['accession'], [])
        comparable = row['label'] in decisive and len(observed) == 1 and observed[0] in decisive
        comparisons.append({'accession':row['accession'], 'reference':row['label'],
                            'observed':observed,
                            'agreement':observed[0] == row['label'] if comparable else None})
    comparable_count = sum(row['agreement'] is not None for row in comparisons)
    agreement_count = sum(row['agreement'] is True for row in comparisons)
    calls = [read_json(p) for p in sorted((root / "model_calls").glob("*.json"))]
    tokens = Counter()
    for call in calls:
        usage = (call.get("raw_response") or {}).get("usage_metadata") or {}
        for key, value in usage.items():
            if isinstance(value, int): tokens[key] += value
    counts = {stage: dict(sorted(Counter(item["status"] for item in rows).items())) for stage, rows in items.items()}
    conversions = [conversion_statistics(item) for item in items['metadata_conversion']]
    events = [json.loads(line) for line in (root / "events.jsonl").read_text().splitlines()] if (root / "events.jsonl").exists() else []
    providers = {}
    for event in events:
        if event["event_type"] != "provider_request":
            continue
        attrs = event.get("attributes") or {}
        provider = attrs.get("provider") or event["component"]
        total = providers.setdefault(provider, {"requests": 0, "attempts": 0, "retries": 0, "duration_seconds": 0})
        attempts = int(attrs.get("attempts") or 1)
        total["requests"] += 1
        total["attempts"] += attempts
        total["retries"] += max(0, attempts - 1)
        total["duration_seconds"] += float(event.get("duration_seconds") or 0)
    final = read_json(root / "atlas.json") if (root / "completion.json").exists() else None
    frozen_review_input = None
    if final is not None:
        frozen_path = trace_directory(root) / "02_reviewed_datasets.json"
        frozen_records = read_json(frozen_path)["accessions"]
        frozen_review_input = {"sha256": digest(frozen_path),
            "targets": target_inventory(frozen_records),
            "samples": sample_inventory(frozen_records),
            "metadata_status_counts": dict(Counter(row.get("metadata_status") for row in frozen_records))}
    cache_log = root / "ontology_cache_calls.jsonl"
    cache_calls = [json.loads(line) for line in cache_log.read_text().splitlines()] if cache_log.exists() else []
    detail_path = root / "harmonization_details.json"
    details = read_json(detail_path) if detail_path.exists() else []
    from .metrics import model_statistics, cost_estimate, elapsed_statistics, unresolved_items, conversion_invocation_statistics
    embeddings = [read_json(p) for p in sorted((root / 'embedding_calls').glob('*.json'))]
    measurements = [read_json(p) for p in sorted((root / 'measurements').glob('*.json'))]
    text_coverage = publication_text_coverage(items['publication_text'])
    known_eligible = {r['accession'] for r in references['assessments'] if r['label']=='relevant'}
    discovered = set(target_inventory(discovery)['accessions'])
    pause = read_json(root/'paused.json') if (root/'paused.json').exists() else None
    unresolved = unresolved_items(final, details)
    if pause is not None:
        unresolved.append({'kind':'workload_pause', 'phase':pause.get('phase'),
            'reason':pause.get('reason'), 'evidence':'paused.json',
            'action':'Refine the query or obtain an explicit workload-limit change before continuing.'})
    return {"benchmark": "myositis-native-ta-reference-v2",
            "execution_state": 'completed' if final is not None else 'paused' if pause is not None else 'incomplete',
            "pause": pause,
            "evaluation_coverage": {'review_checkpoint_count':len(items['thematic_review']),
                'harmonization_checkpoint_count':len(items['harmonization']), 'published':final is not None,
                'retained_scope':'Current review projection; unresolved candidates remain retained.' if items['thematic_review']
                    else 'Unreviewed candidates; no review checkpoint exists.'},
            "candidate_samples": sample_inventory(metadata),
            "model_statistics": model_statistics(calls, events),
            "unresolved_items": unresolved,
            "cost_estimate": cost_estimate(calls, embeddings),
            "timing": elapsed_statistics(measurements),
            "publication_text_coverage": text_coverage,
            "review_context_coverage": [{'key':item.get('key'), 'metadata_context':((item.get('payload') or {}).get('review') or {}).get('metadata_context')}
                                        for item in items['thematic_review']],
            "known_eligible_coverage": {'known_eligible':sorted(known_eligible), 'discovered':sorted(known_eligible & discovered),
                'missing':sorted(known_eligible-discovered), 'scope':'reference inventory, not exhaustive recall'},
            "reference_disclosure": read_json(root/'reference_provenance.json') if (root/'reference_provenance.json').exists() else references.get('disclosure'),
            "native_metadata_statuses": {d['dataset_id']:d.get('metadata_status') for d in final['datasets']} if final else None,
            "native_review_statuses": {p['publication_id']:(p.get('review') or {}).get('status') for p in final['publications']} if final else None,
            "provider_provenance": {r['datalink_id']:r.get('metadata_repository') for r in metadata}, "report_source_sha256": digest(__file__),
            "reference_type": references.get("reference_type"),
            "runtime": read_json(root / "configuration.json"), "resolved_queries": views.resolved_queries(),
            "publications": len(views.publications()), "discovery": target_inventory(discovery),
            "metadata": target_inventory(metadata), "retained": target_inventory(review["accessions"]),
            "retained_samples": sample_inventory(review["accessions"]),
            "frozen_live_review_input": frozen_review_input,
            "metadata_relationships": relationship_inventory(metadata),
            "discovery_relationships": relationship_inventory(discovery),
            "repository_coverage": {"discovery": repository_coverage(discovery),
                "metadata": repository_coverage(metadata),
                "retained": repository_coverage(review["accessions"])},
            "harmonization_outcomes": harmonization_outcomes(details),
            "published_harmonization_target_inventory": published_target_inventory(final, details),
            "final_atlas_summary": final.get("summary") if final else None,
            "final_dataset_statuses": {item["dataset_id"]: item["status"] for item in final["datasets"]} if final else None,
            "invocations": [read_json(p) for p in sorted((root / "invocations").glob("*.json"))],
            "checkpoint_status_counts": counts, "review_comparisons": comparisons,
            "conversions": conversions,
            "review_agreement": {"agree": agreement_count,
                "disagree": sum(row['agreement'] is False for row in comparisons),
                "comparable": comparable_count,
                "agreement_rate": agreement_count / comparable_count if comparable_count else None,
                "reference_ambiguous": sum(row['reference'] == 'unsure' for row in comparisons),
                "scope": "Agreement compares decisive reference labels with a single decisive validated pipeline decision. Missing, uncertain and conflicting outcomes are unscored; assessed counts reference assessments, not completed pipeline reviews.",
                "assessed": len(comparisons),
                "uncertain": sum(row["observed"] == ["unsure"] for row in comparisons),
                "missing": sum(not row["observed"] for row in comparisons),
                "conflicting": sum(len(row["observed"]) > 1 for row in comparisons),
                "unresolved_or_conflicting": sum(len(row["observed"]) != 1 or row["observed"] == ["unsure"]
                                                 for row in comparisons)},
            "model_calls": len(calls), "model_calls_by_stage": dict(Counter(str(call.get("call_name")) for call in calls)),
            "generation_model_versions": sorted({call["raw_response"]["model_version"] for call in calls
                if (call.get("raw_response") or {}).get("model_version")}),
            "generation_request_attempts": sum((call.get("request_trace") or {}).get("attempts", 0) for call in calls),
            "generation_calls_without_attempt_counts": sum("attempts" not in (call.get("request_trace") or {}) for call in calls),
            "generation_calls_with_reported_token_usage": sum(bool((call.get("raw_response") or {}).get("usage_metadata")) for call in calls),
            "reported_token_usage": dict(tokens),
            "embedding_token_usage": sum(u["token_count"] for c in embeddings for u in c.get("reported_usage", []) if u.get("token_count") is not None) if any(u.get("token_count") is not None for c in embeddings for u in c.get("reported_usage", [])) else None,
            "embedding_calls": [read_json(p) for p in sorted((root / "embedding_calls").glob("*.json"))],
            "observed_ta_http_calls": [read_json(p) for p in sorted((root / "http_calls").glob("*.json"))],
            "observed_provider_request_events": providers,
            "ontology_response_cache": {"lookups": len(cache_calls), "hits": sum(item["hit"] for item in cache_calls),
                "scope": "OntoStore.get_cached_response; inherited response cache cleared; other in-memory caches not instrumented"},
            "conversion_summaries": [event for event in events if event["event_type"] == "conversion_finished"],
            "conversion_invocations": conversion_invocation_statistics(events),
            "msc_preparation_cache_hits": sum(event["event_type"] == "preparation_cache_hit" for event in events),
            "stage_events": [event for event in events if event["event_type"] in {"stage_finished", "stage_completed"}],
            "measurements": [read_json(p) for p in sorted((root / "measurements").glob("*.json"))],
            "completion": read_json(root / "completion.json") if (root / "completion.json").exists() else None,
            "limitations": ["Agent-reviewed references are not expert gold standards.",
                "Accession counts are not independent cohorts; sample identifiers are not unique donors.",
                "Warm ontology indexes, fresh run checkpoints; live timings are one observational baseline.",
                "TA HTTP calls and MSC terminal request events are separate measured scopes; logical conversion retries are not transport retries.",
                "Embedding statistics are reported only when supplied by the provider; missing usage is null, not zero.",
                "Resume phase timing includes any retried upstream stages; outer complete timing overlaps its review and harmonization timings.",
                "Query negatives and HAS_DATA:y constrain recall; this is not an exhaustive disease catalogue.",
                "Offline reconstruction does not repeat live retrieval or model inference."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "discovery", "metadata", "complete", "report", "reconstruct", "replay"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source-cache", type=Path)
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--source-run", type=Path)
    args = parser.parse_args()
    if args.command == 'replay':
        if not args.source_run:
            parser.error('replay requires --source-run')
        from .replay import replay_frozen
        replay_frozen(args.root, args.source_run)
        return
    if args.command == "report":
        report = build_report(args.root)
        write_json(args.root / "benchmark_report.json", report)
        write_json(args.root / "unresolved_items.json", report["unresolved_items"])
        return
    if args.command == "reconstruct":
        write_json(args.root / "reconstructed_atlas.json", reconstruct_atlas(args.root))
        return
    args.root.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(args.root / 'run.log')
    file_handler.setLevel(logging.DEBUG)
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.addFilter(lambda record: record.levelno >= logging.WARNING or record.name == __name__)
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        handlers=[file_handler, console])
    logging.getLogger().addHandler(EventRecorder(args.root / "events.jsonl"))
    logging.getLogger("meta_standards_converter.operations").setLevel(logging.DEBUG)
    for name in ("urllib3", "httpx", "httpcore", "google.auth"):
        logging.getLogger(name).setLevel(logging.WARNING)
    def interrupt(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")
    signal.signal(signal.SIGTERM, interrupt)
    if args.command == "prepare":
        if not args.source_cache or not args.model_config:
            parser.error("prepare requires --source-cache and --model-config")
        with measured(args.root, "cache-setup"):
            prepare(args.root, args.source_cache, args.model_config)
    else:
        try:
            run_phase(args.root, args.command)
        except WorkloadPause as error:
            write_json(args.root / 'paused.json', {'phase':args.command, 'reason':str(error), 'inventory_preserved':True})
            logging.getLogger(__name__).warning('%s', error)
            raise SystemExit(2)


if __name__ == "__main__":
    main()
