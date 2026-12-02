"""Structured whole-study recovery eligibility shared by resume and reporting."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import time

_active = ContextVar('ta_metadata_retry_scope', default=None)


def provider_issues(payload):
    """Only the latest attempt is authoritative; never interpret warning text."""
    outcome = payload.get('last_failure', payload.get('outcome', {}))
    if not isinstance(outcome, dict):
        return []
    found = {}
    for diagnostic in outcome.get('diagnostics', []):
        if not isinstance(diagnostic, dict) or diagnostic.get('code') == 'provider_recovered':
            continue
        issue = diagnostic.get('provider_issue')
        if not isinstance(issue, dict) or not isinstance(issue.get('error'), dict):
            continue
        key = issue['error'].get('correlation_id') or json.dumps(issue, sort_keys=True)
        found[key] = issue
    return list(found.values())


def retryable_provider_issues(item):
    if not item or item.get('status') in {'terminal_error', 'no_data'}:
        return []
    if "provider_issues" in item:
        return item["provider_issues"]
    return [issue for issue in provider_issues(item.get('payload') or {})
            if issue.get('reason') in {'provider_response_invalid', 'provider_transport_failure', 'provider_http_failure'}
            and issue['error'].get('retry_category') == 'retryable']


def has_packages(item):
    return bool(item and (item.get("package_count") if "package_count" in item else (item.get("payload") or {}).get("packages")))


def has_provider_retry(item):
    if item and "has_provider_retry" in item:
        return item["status"] not in {"terminal_error", "no_data"} and item["has_provider_retry"]
    return bool(retryable_provider_issues(item))


def retry_at(item):
    item = item or {}
    payload = item.get("payload") or {}
    values = [item.get("retry_at"), payload.get("next_retry_at"),
              *[issue.get("retry_at") for issue in retryable_provider_issues(item)]]
    later = max((v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)
                 and math.isfinite(v)), default=0)
    if (item.get("error_type") == "ParseError" and item.get("status") == "retryable_error"
            and item.get("key", "").startswith("geo:") and item.get("last_attempt_at")):
        when = datetime.fromisoformat(item["last_attempt_at"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        hours = min(24, 2 ** min(5, max(0, (item.get("attempt_count") or 1) - 1)))
        later = max(later, when.timestamp() + hours * 3600)
    return later


def _version(item):
    if item.get('storage_attempt') or item.get('legacy_version'):
        return item.get('storage_attempt') or item['legacy_version']
    return hashlib.sha256(json.dumps(item.get('payload'), sort_keys=True).encode()).hexdigest()


@dataclass
class RetryScope:
    store_path: str
    selected: dict
    attempted: set = field(default_factory=set)
    completed_imports: dict = field(default_factory=dict)

    def allows(self, key, saved):
        return (key not in self.attempted and key in self.selected
                and self.selected[key] == _version(saved)
                and self.completed_imports.get(key) != self.selected[key]
                and has_provider_retry(saved) and retry_at(saved) <= time.time())

    def stale(self, key, saved):
        return key in self.selected and self.selected[key] != _version(saved)


def current_retry_scope(store):
    scope = _active.get()
    return scope if store is not None and scope is not None and scope.store_path == str(store.path) else None


def resume_metadata_selection(store, imported, *, items=None):
    """Partition current attempts between fresh imports and ordinary provider recovery."""
    reused_imports, provider_retries = {}, []
    from .conversion_scope import excluded_keys
    excluded = excluded_keys(store)
    if items is None:
        items = store.items("metadata_conversion", summary=True)
    for item in items:
        key, attempt = item["key"], item.get("storage_attempt")
        if key in excluded:
            continue
        if (attempt and imported.get(key) == attempt and item["status"] == "available"
                and item.get("error_type") != "ManualRetry"):
            reused_imports[key] = attempt
        elif has_provider_retry(item):
            provider_retries.append(key)
    return reused_imports, provider_retries


@contextmanager
def metadata_retry_scope(store, *, completed_imports=None, items=None):
    from .conversion_scope import excluded_keys
    excluded = excluded_keys(store)
    if items is None:
        items = store.items("metadata_conversion", summary=True)
    scope = RetryScope(str(store.path), {item['key']: _version(item)
        for item in items if item['key'] not in excluded and has_provider_retry(item)},
        completed_imports=completed_imports or {})
    token = _active.set(scope)
    try:
        yield scope
    finally:
        _active.reset(token)


METADATA_ACTIONABLE = frozenset({'pending', 'changed_input', 'manual_retry', 'provider_recovery'})


def metadata_work_state(saved, *, compatible, key=None, scope=None, allow_provider_recovery=False):
    """One eligibility policy for collection and bounded worker selection."""
    if not saved:
        return 'pending'
    if not compatible:
        return 'changed_input'
    if scope and (key in scope.attempted or scope.stale(key, saved)):
        return 'attempted'
    if retry_at(saved) > time.time():
        return 'cooldown'
    if saved.get('status') == 'terminal_error':
        return 'terminal_error'
    if saved.get('error_type') == 'ManualRetry':
        return 'manual_retry'
    if (scope and scope.allows(key, saved)) or (scope is None and allow_provider_recovery and has_provider_retry(saved)):
        return 'provider_recovery'
    if saved.get('status') in {'available', 'no_data'} or has_packages(saved):
        return 'reused'
    return 'pending'
