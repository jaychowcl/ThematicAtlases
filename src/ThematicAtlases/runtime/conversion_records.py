"""Ordered, attempt-bound metadata references for managed collection and review."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3

from ThematicAtlases.miniml_boundary import (
    MINIML_CHECKPOINT_PAYLOAD_VERSION, MINIML_SCHEMA_VERSION, canonicalize_miniml_package,
)
from . import conversion_blocks as blocks

SOURCE = "_atlas_conversion_reference"
_active_store = ContextVar("atlas_reference_store", default=None)


@contextmanager
def reference_scope(store):
    token = _active_store.set(store)
    try:
        yield
    finally:
        _active_store.reset(token)


def references_enabled(store):
    return store is not None and store is _active_store.get() and hasattr(store, "put_conversion")


def package_header(package):
    series = package.get("series") or {}
    header = {"series": {k: series[k] for k in ("iid", "accession") if k in series}}
    evidence = package.get("extensions", {}).get("insdc", {}).get("records", ())
    if any(r.get("kind") == "source_fallback" and r.get("provider") == "ena"
           and r.get("metadata", {}).get("source") == "ena" for r in evidence):
        header["extensions"] = {"insdc": {"records": [
            {"kind": "source_fallback", "provider": "ena", "metadata": {"source": "ena"}}
        ]}}
    return header


def inline_payload(db, key, version):
    for table in ("checkpoint_items", "checkpoint_attempt_history"):
        for (raw,) in db.execute(f"SELECT payload FROM {table} WHERE stage='metadata_conversion' AND item_key=?", (key,)):
            if raw:
                value = json.loads(raw)
                if (value.get("attempt_id") or hashlib.sha256(raw.encode()).hexdigest()) == version:
                    return value
    raise ValueError(f"Missing inline metadata attempt for {key}")


def _same_json_order(left, right):
    """Check whether using the stored value reproduces the canonical JSON exactly."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return (len(left) == len(right) and
                all(k == other and _same_json_order(value, normalized)
                    for (k, value), (other, normalized) in zip(left.items(), right.items())))
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json_order(v, n) for v, n in zip(left, right))
    if isinstance(left, float):
        return left.hex() == right.hex()
    return left == right


@dataclass(frozen=True)
class ConversionSource:
    database: Path
    key: str
    attempt: str | None
    legacy_version: str | None
    canonical: bool
    index: int | None
    receipt_keys: tuple

    def connect(self):
        return closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=30))

    def package(self):
        if self.index is None:
            return None
        with self.connect() as db:
            if self.attempt:
                value = blocks.read_json(db, self.attempt, f"package/{self.index}")
            else:
                value = inline_payload(db, self.key, self.legacy_version)["packages"][self.index]
        return value if self.canonical else canonicalize_miniml_package(value)

    def receipt(self):
        with self.connect() as db:
            if self.attempt:
                value = blocks.read_conversion(db, self.attempt, with_packages=False)
            else:
                value = inline_payload(db, self.key, self.legacy_version)
        return blocks.ConversionReceipt(value, {"key": self.key, "storage_attempt": self.attempt}, self.index)

    @contextmanager
    def output_receipt(self):
        if self.attempt:
            with self.connect() as db, blocks.streaming_receipt(db, self.attempt) as receipt:
                yield {key: receipt[key] for key in self.receipt_keys}
        else:
            yield self.receipt()


def projected_payload(store, saved):
    """Read identity and routing evidence without expanding the diagnostic streams."""
    base = ConversionSource(store.path.resolve(), saved["key"], saved.get("storage_attempt"),
                            saved.get("legacy_version"), False, None, ())
    generation = None
    if not base.attempt and hasattr(store, 'legacy_projection'):
        generation, cached = store.legacy_projection(base.key, base.legacy_version)
        if cached is not None:
            return (replace(base, canonical=cached['canonical'], receipt_keys=tuple(cached['keys'])),
                    cached['payload'], cached['headers'])
    with base.connect() as db:
        if base.attempt:
            layout = blocks.read_json(db, base.attempt, "layout")
            body = layout["body"]
            count = layout["packages"] or 0
            headers = layout.get("package_headers")
        else:
            body = inline_payload(db, base.key, base.legacy_version)
            count = len(body["packages"]) if isinstance(body.get("packages"), list) else 0
            headers = None
        supported = (body.get("miniml_checkpoint_payload_version") == MINIML_CHECKPOINT_PAYLOAD_VERSION
                     and body.get("miniml_schema_version") == MINIML_SCHEMA_VERSION)
        canonical = supported and headers is not None
        if not supported:
            headers = []
        elif headers is None:
            # Legacy inline and previously written block attempts retain their exact versions.
            headers = []
            canonical = True
            for index in range(count):
                value = blocks.read_json(db, base.attempt, f"package/{index}") if base.attempt else body["packages"][index]
                try:
                    normalized = canonicalize_miniml_package(value)
                    header = package_header(normalized)
                    canonical = canonical and _same_json_order(value, normalized)
                    del normalized
                except (TypeError, ValueError):
                    headers = []
                    break
                headers.append(header)
                del value
        keys = tuple(k for k in body if k != "packages")
        outcome = body.get("outcome") or {}
        projected = {"outcome": {k: outcome[k] for k in ("completeness", "validation") if k in outcome}}
    if generation is not None:
        store.save_legacy_projection(base.key, base.legacy_version, generation, dict(
            canonical=canonical, keys=keys, payload=projected, headers=headers))
    return replace(base, canonical=canonical, receipt_keys=keys), projected, headers


def materialize_record(record, *, receipts=None):
    source = record.get(SOURCE)
    alternatives = record.get("metadata_alternatives")
    if source is None and not alternatives:
        return record
    result = dict(record)
    if source is not None:
        del result[SOURCE]
        result["accession_metadata"] = source.package()
        key = (source.database, source.key, source.attempt, source.legacy_version)
        if receipts is None:
            receipt = source.receipt()
        elif key in receipts:
            receipt = blocks.ConversionReceipt(receipts[key], {"key": source.key, "storage_attempt": source.attempt}, source.index)
        else:
            receipt = receipts[key] = source.receipt()
        equivalent = getattr(record.get("metadata_conversion"), "equivalent_studies", None)
        if equivalent:
            receipt = blocks.ConversionReceipt(receipt, {"key": source.key, "storage_attempt": source.attempt}, source.index)
            receipt.equivalent_studies = equivalent
        result["metadata_conversion"] = receipt
    if alternatives:
        result["metadata_alternatives"] = [materialize_record(value, receipts=receipts) for value in alternatives]
    return result


def materialized_records(records):
    # Full public results share each immutable source payload across its sibling packages.
    receipts = {}
    return [materialize_record(record, receipts=receipts) for record in records]


def record_package(record):
    source = record.get(SOURCE)
    return source.package() if source else record.get("accession_metadata")


def package_order(value):
    digest, length = hashlib.sha256(), 0
    for piece in json.JSONEncoder(sort_keys=True, default=str).iterencode(value):
        digest.update(piece.encode())
        length += len(piece)
    return length, digest.hexdigest()


@lru_cache(maxsize=512)
def source_package_order(source):
    return package_order(source.package())


class OutputRecords(list):
    """Let the JSON writer visit one complete record at a time, including alternatives."""
    def __iter__(self):
        for record in super().__iter__():
            fields = dict(record)
            if fields.get("metadata_alternatives"):
                fields["metadata_alternatives"] = OutputRecords(fields["metadata_alternatives"])
            source = fields.pop(SOURCE, None)
            if source is None:
                yield fields
                continue
            fields["accession_metadata"] = source.package()
            with source.output_receipt() as receipt:
                fields["metadata_conversion"] = receipt
                yield fields


def output_value(value):
    if isinstance(value, list) and any(isinstance(r, dict) and (SOURCE in r or r.get("metadata_alternatives")) for r in value):
        return OutputRecords(value)
    if isinstance(value, dict) and isinstance(value.get("accessions"), list):
        return {**value, "accessions": output_value(value["accessions"])}
    return value
