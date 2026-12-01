"""Immutable conversion attempts and checksummed, independently compressed SQLite blocks."""
from array import array
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import struct
from tempfile import TemporaryFile
from uuid import uuid4
import zlib

from .metadata_recovery import provider_issues, retry_at, retryable_provider_issues

BLOCK_SIZE = 4 * 1024 * 1024
FORMAT = "ta-conversion-blocks/1"
ABSENT = object()
INDEX = struct.Struct(">Q")
ENCODER = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), sort_keys=True)


class ConversionReceipt(dict):
    """JSON-compatible discovery projection with its immutable source location."""
    def __init__(self, payload, saved, index):
        super().__init__((k, v) for k, v in payload.items() if k != "packages")
        self.attempt = (saved or {}).get("storage_attempt")
        self.key = (saved or {}).get("key")
        self.index = index


def create_tables(db, schema="main"):
    for table, columns in (
        ("checkpoint_streams", "blocks INTEGER NOT NULL, size INTEGER NOT NULL, sha256 BLOB NOT NULL, "
         "PRIMARY KEY(attempt, stream)"),
        ("checkpoint_blocks", "number INTEGER NOT NULL, codec TEXT NOT NULL, size INTEGER NOT NULL, "
         "sha256 BLOB NOT NULL, data BLOB NOT NULL CHECK(length(data)<=4194304), "
         "PRIMARY KEY(attempt, stream, number)"),
    ):
        db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
                   f"(attempt TEXT NOT NULL, stream TEXT NOT NULL, {columns}) WITHOUT ROWID")


def json_bytes(value):
    """Encode JSON without allocating one escaped copy of a potentially huge string."""
    if isinstance(value, str) and len(value) > 65536:
        yield b'"'
        for start in range(0, len(value), 65536):
            yield json.dumps(value[start:start + 65536])[1:-1].encode("ascii")
        yield b'"'
    elif isinstance(value, dict):
        yield b"{"
        for i, (key, item) in enumerate(value.items()):
            if i:
                yield b","
            yield from json_bytes(key)
            yield b":"
            yield from json_bytes(item)
        yield b"}"
    elif isinstance(value, (list, tuple)):
        yield b"["
        for i, item in enumerate(value):
            if i:
                yield b","
            yield from json_bytes(item)
        yield b"]"
    else:
        yield json.dumps(value, separators=(",", ":")).encode("ascii")


class BlockWriter:
    def __init__(self, db, attempt, stream, schema="main"):
        self.db, self.attempt, self.stream, self.schema = db, attempt, stream, schema
        self.buffer = bytearray()
        self.blocks = self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data):
        view = memoryview(data)
        while view:
            length = min(len(view), BLOCK_SIZE - len(self.buffer))
            self.buffer.extend(view[:length])
            view = view[length:]
            if len(self.buffer) == BLOCK_SIZE:
                self.flush()

    def flush(self):
        if not self.buffer:
            return
        raw = self.buffer
        packed = zlib.compress(raw, level=1)
        codec, data = ("zlib", packed) if len(packed) < len(raw) else ("raw", raw)
        self.db.execute(f"INSERT INTO {self.schema}.checkpoint_blocks VALUES (?,?,?,?,?,?,?)",
                        (self.attempt, self.stream, self.blocks, codec, len(raw),
                         hashlib.sha256(raw).digest(), data))
        self.digest.update(raw)
        self.blocks += 1
        self.size += len(raw)
        raw.clear()

    def finish(self):
        self.flush()
        self.db.execute(f"INSERT INTO {self.schema}.checkpoint_streams VALUES (?,?,?,?,?)",
                        (self.attempt, self.stream, self.blocks, self.size, self.digest.digest()))


def write_json(db, attempt, stream, value, schema="main"):
    writer = BlockWriter(db, attempt, stream, schema)
    for piece in json_bytes(value):
        writer.write(piece)
    writer.finish()


def read_blocks(db, attempt, stream):
    expected = db.execute("SELECT blocks,size,sha256 FROM main.checkpoint_streams WHERE attempt=? AND stream=?",
                          (attempt, stream)).fetchone()
    message = f"Invalid checkpoint blocks for {attempt}/{stream}"
    if expected is None:
        raise ValueError(message + ": missing stream")
    digest = hashlib.sha256()
    count = total = 0
    rows = db.execute("SELECT number,codec,size,sha256,data FROM main.checkpoint_blocks "
                      "WHERE attempt=? AND stream=? ORDER BY number", (attempt, stream))
    for number, codec, size, checksum, data in rows:
        if number != count or size < 1 or size > BLOCK_SIZE or len(data) > BLOCK_SIZE:
            raise ValueError(message + ": block length or sequence")
        if codec == "zlib":
            decoder = zlib.decompressobj()
            try:
                raw = decoder.decompress(data, size + 1)
            except zlib.error as exc:
                raise ValueError(message + ": invalid compression") from exc
            if not decoder.eof or decoder.unused_data:
                raise ValueError(message + ": truncated or excessive compressed data")
        elif codec == "raw":
            raw = data
        else:
            raise ValueError(message + ": unknown compression")
        if len(raw) != size or hashlib.sha256(raw).digest() != checksum:
            raise ValueError(message + ": block checksum or size")
        count += 1
        total += size
        digest.update(raw)
        yield raw
    if (count, total, digest.digest()) != tuple(expected):
        raise ValueError(message + ": stream checksum or block count")


def read_json(db, attempt, stream):
    return json.loads(b"".join(read_blocks(db, attempt, stream)))


def is_marker(payload):
    return isinstance(payload, dict) and payload.get("_storage") == FORMAT


def _sorted_json(value):
    if isinstance(value, dict):
        return {k: _sorted_json(value[k]) for k in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_sorted_json(v) for v in value]
    return value


class WarningPool:
    def __init__(self, db, attempt, schema):
        self.writer = BlockWriter(db, attempt, "warnings", schema)
        self.ids = {}
        self.previous = ABSENT
        self.previous_id = None

    def intern(self, warning):
        # Canonical key order makes MSC object and JSON history representations identical.
        if warning is self.previous:
            return self.previous_id
        canonical = _sorted_json(warning)
        digest = hashlib.sha256()
        prefix = bytearray()
        for part in json_bytes(canonical):
            digest.update(part)
            if prefix is not None:
                if len(prefix) + len(part) <= 65536:
                    prefix.extend(part)
                else:
                    prefix = None
        key = digest.digest()
        ordinal = self.ids.get(key)
        if ordinal is None:
            ordinal = len(self.ids)
            self.ids[key] = ordinal
            if prefix is None:
                for part in json_bytes(canonical):
                    self.writer.write(part)
            else:
                self.writer.write(prefix)
            self.writer.write(b"\n")
        self.previous, self.previous_id = warning, ordinal
        return ordinal


def _warnings(db, attempt):
    result, tail = [], bytearray()
    for block in read_blocks(db, attempt, "warnings"):
        pieces = block.split(b"\n")
        if len(pieces) > 1:
            tail.extend(pieces[0])
            pieces[0] = tail
            # Decoding a block of JSON lines together interns the repeated keys
            # within the block, which matters for millions of structured warnings.
            result.extend(json.loads(b"[" + b",".join(pieces[:-1]) + b"]"))
            tail = bytearray()
        tail.extend(pieces[-1])
    if tail:
        raise ValueError(f"Unterminated diagnostic in {attempt}")
    return result


def _receipt(value):
    if not hasattr(value, "to_dict"):
        return value
    # MSC's to_dict projects other fields but eagerly copies every diagnostic.
    from dataclasses import replace
    receipt = replace(value, diagnostics=[]).to_dict()
    receipt["diagnostics"] = value.diagnostics
    return receipt


def write_conversion(db, *, packages, fields, outcome=ABSENT, last_failure=ABSENT, schema="main", attempt=None, package_headers=None):
    attempt = attempt or uuid4().hex
    pool = WarningPool(db, attempt, schema)
    paths, issues = [], {}
    body = dict(fields)
    latest = "last_failure" if last_failure is not ABSENT else "outcome"

    def references(values, path):
        writer = BlockWriter(db, attempt, f"refs/{len(paths)}", schema)
        for value in values:
            diagnostic = value.to_dict() if hasattr(value, "to_dict") else value
            writer.write(INDEX.pack(pool.intern(diagnostic)))
            if path == [latest, "diagnostics"] and isinstance(diagnostic, dict) and diagnostic.get("provider_issue"):
                for issue in provider_issues({"outcome": {"diagnostics": [diagnostic]}}):
                    key = issue["error"].get("correlation_id") or ENCODER.encode(issue)
                    issues[key] = issue
        writer.finish()
        paths.append(path)
        return []

    for name, value in (("outcome", outcome), ("last_failure", last_failure)):
        if value is ABSENT:
            continue
        receipt = _receipt(value)
        if not isinstance(receipt, dict):
            body[name] = receipt
            continue
        receipt = dict(receipt)
        if isinstance(receipt.get("diagnostics"), (tuple, list)):
            receipt["diagnostics"] = references(receipt["diagnostics"], [name, "diagnostics"])
        if isinstance(receipt.get("dataset_outcomes"), dict):
            datasets = dict(receipt["dataset_outcomes"])
            receipt["dataset_outcomes"] = datasets
            for key, dataset in datasets.items():
                if not isinstance(dataset, dict) or not isinstance(dataset.get("history"), (list, tuple)):
                    continue
                history = list(dataset["history"])
                datasets[key] = {**dataset, "history": history}
                for i, stage in enumerate(history):
                    if isinstance(stage, dict) and isinstance(stage.get("diagnostics"), (list, tuple)):
                        history[i] = {**stage, "diagnostics": references(stage["diagnostics"],
                                      [name, "dataset_outcomes", key, "history", i, "diagnostics"])}
        body[name] = receipt
    pool.writer.finish()
    if packages is not ABSENT and not isinstance(packages, (list, tuple)):
        body["packages"] = packages
        packages = ABSENT
    package_count = 0
    if packages is not ABSENT:
        for package in packages:
            write_json(db, attempt, f"package/{package_count}", package, schema)
            package_count += 1
    layout = {"body": body, "paths": paths, "packages": package_count if packages is not ABSENT else None}
    if package_headers is not None:
        if len(package_headers) != package_count:
            raise ValueError("Checkpoint package index does not match package count")
        layout["package_headers"] = package_headers
    write_json(db, attempt, "layout", layout, schema)
    # Persist actionable causes separately. Only status scalars enter the normalized ledgers.
    item = {"status": "available", "payload": {"outcome": {"diagnostics": [
        {"provider_issue": issue} for issue in issues.values()]}, "next_retry_at": fields.get("next_retry_at")}}
    actionable = retryable_provider_issues(item)
    write_json(db, attempt, "issues", actionable, schema)
    def short_string(value):
        return value if isinstance(value, str) and len(value) <= 512 else None

    result = body.get("outcome")
    completeness = result.get("completeness") if isinstance(result, dict) else None
    return {"_storage": FORMAT, "attempt": attempt, "package_count": package_count,
            "input_hash": short_string(fields.get("input_hash")), "completeness": short_string(completeness),
            "has_provider_retry": bool(actionable), "retry_at": retry_at(item)}


def read_conversion(db, attempt, *, with_packages=True):
    layout = read_json(db, attempt, "layout")
    payload = layout["body"]
    warnings = _warnings(db, attempt)
    used = bytearray(len(warnings))

    def occurrence(number):
        warning = warnings[number]
        if used[number]:
            return deepcopy(warning)
        used[number] = 1
        return warning

    for i, path in enumerate(layout["paths"]):
        parent = payload
        for key in path[:-1]:
            parent = parent[key]
        values = []
        for block in read_blocks(db, attempt, f"refs/{i}"):
            if len(block) % INDEX.size:
                raise ValueError(f"Truncated diagnostic references in {attempt}")
            try:
                values.extend(occurrence(number) for number, in INDEX.iter_unpack(block))
            except IndexError as exc:
                raise ValueError(f"Invalid diagnostic reference in {attempt}") from exc
        parent[path[-1]] = values
    if with_packages and layout["packages"] is not None:
        payload["packages"] = [read_json(db, attempt, f"package/{i}") for i in range(layout["packages"])]
    return payload


@contextmanager
def streaming_receipt(db, attempt):
    """Expose the public receipt to a JSON encoder one diagnostic occurrence at a time."""
    layout = read_json(db, attempt, "layout")
    body = layout["body"]
    with ExitStack() as resources:
        @lru_cache(maxsize=1)
        def warning_index():
            # Ordinals can revisit any prior warning. Keep the bytes on disk and
            # only one offset per distinct warning in memory for this export.
            pool = resources.enter_context(TemporaryFile())
            for block in read_blocks(db, attempt, "warnings"):
                pool.write(block)
            pool.seek(0)
            offsets = array("Q", [0])
            for line in pool:
                if not line.endswith(b"\n"):
                    raise ValueError(f"Unterminated diagnostic in {attempt}")
                offsets.append(offsets[-1] + len(line))
            return pool, offsets

        class Occurrences(list):
            def __init__(self, stream):
                self.stream = stream
                row = db.execute("SELECT size FROM checkpoint_streams WHERE attempt=? AND stream=?",
                                 (attempt, stream)).fetchone()
                if row is None or row[0] % INDEX.size:
                    raise ValueError(f"Invalid diagnostic references in {attempt}/{stream}")
                self.count = row[0] // INDEX.size
                if not self.count:
                    # JSONEncoder skips iteration over empty lists.
                    for _ in read_blocks(db, attempt, stream):
                        raise ValueError(f"Invalid empty diagnostic stream in {attempt}")

            def __len__(self):
                return self.count

            def __iter__(self):
                pool, offsets = warning_index()
                for block in read_blocks(db, attempt, self.stream):
                    if len(block) % INDEX.size:
                        raise ValueError(f"Truncated diagnostic references in {attempt}")
                    for (ordinal,) in INDEX.iter_unpack(block):
                        if ordinal >= len(offsets) - 1:
                            raise ValueError(f"Invalid diagnostic reference in {attempt}")
                        pool.seek(offsets[ordinal])
                        yield json.loads(pool.read(offsets[ordinal + 1] - offsets[ordinal]))

        for i, path in enumerate(layout["paths"]):
            parent = body
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = Occurrences(f"refs/{i}")
        yield body
