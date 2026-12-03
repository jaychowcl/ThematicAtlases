"""Trace-scoped scheduling policy and ownership for scientific runners."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import wraps
import fcntl
import hashlib
import os
from pathlib import Path
from threading import get_ident

_current = ContextVar("atlas_trace_runner", default=None)


class RunnerBusy(RuntimeError):
    """Another scientific runner holds the trace."""


def runner_mode():
    active = _current.get()
    mode = active[3] if active else os.environ.get("TA_RUNNER_MODE")
    if mode not in {None, "sequential", "overlap"}:
        raise ValueError("TA_RUNNER_MODE must be sequential or overlap")
    return mode


def active_directory():
    active = _current.get()
    return active[0] if active else None


@contextmanager
def trace_runner(directory, owner):
    directory = Path(directory).resolve()
    identity = (directory, os.getpid(), get_ident())
    active = _current.get()
    if active and active[:3] == identity:
        yield
        return
    mode = runner_mode()
    sealed_trial = False
    manifest = directory / "00_run_manifest.json"
    if manifest.is_file():
        from .contracts import validate_trace
        configuration = validate_trace(directory)
        changes = (configuration.get("runtime_provenance") or {}).get("implementation_transitions", ())
        if changes:
            operating = changes[-1].get("operating_settings", {})
            if operating.get("TA_REVIEW_PAPER_LIMIT"):
                sealed_trial = True
                workers = operating.get("TA_METADATA_WORKERS")
                permitted = {"1","2"} if operating.get("MSC_COLLECTION_BATCH")=="1" and operating.get("TA_RUNNER_MODE")=="overlap" else {"1"}
                required = {"SCIENTIFIC_PROVIDER_SHARED_LIMITS":"atlas","TA_METADATA_WORKERS":workers}
                required.update({k:operating[k] for k in ("MSC_COLLECTION_BATCH","MSC_COLLECTION_IO_WORKERS",
                    "TA_COLLECTION_REPAIR_BATCH","TA_GEO_PREFETCH","MSC_GEO_ARCHIVE_CACHE","MSC_COLLECTION_CACHE") if k in operating})
                if workers not in permitted or any(operating.get(k)!=v or os.getenv(k)!=v for k,v in required.items()):
                    raise RunnerBusy("Use the sealed continuation environment for shared API limits and converter scheduling")
            sealed = operating.get("TA_RUNNER_MODE")
            if sealed is not None:
                if sealed not in {"sequential", "overlap"} or mode not in {None, sealed}:
                    raise ValueError("TA_RUNNER_MODE conflicts with the sealed trace")
                mode = sealed
    name = hashlib.sha256(directory.name.encode()).hexdigest()
    exclusive = mode == "sequential" or sealed_trial
    directory.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        # Keep trace-root directories available for trace discovery by older clients.
        locks.enter_context(_own(directory.parent / f".{name}.runner", directory, owner, exclusive))
        legacy = directory.parent / ".stage-worker-locks" / f"{name}.runner"
        if mode is not None or legacy.exists():
            legacy.parent.mkdir(exist_ok=True)
            locks.enter_context(_own(legacy, directory, owner, exclusive))
        token = _current.set((*identity, mode))
        try:
            yield
        finally:
            _current.reset(token)


@contextmanager
def _own(path, directory, owner, exclusive):
    with path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.seek(0)
            detail = handle.read().strip() or "active workflow or stage worker"
            raise RunnerBusy(f"Trace {directory.name} is busy: {detail}") from exc
        if exclusive:
            handle.seek(0)
            handle.truncate()
            handle.write(f"{owner} pid={os.getpid()} thread={get_ident()}")
            handle.flush()
        try:
            yield
        finally:
            if exclusive:
                handle.seek(0)
                handle.truncate()
                handle.flush()


def stage_runner(label):
    """Apply the same policy to standalone worker and snapshot entry points."""
    def decorate(method):
        @wraps(method)
        def guarded(self, trace_dir, *args, **kwargs):
            with trace_runner(trace_dir, kwargs.get("stage", label)):
                return method(self, trace_dir, *args, **kwargs)
        return guarded
    return decorate
