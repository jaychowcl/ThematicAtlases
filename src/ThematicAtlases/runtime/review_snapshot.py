"""Ordered pre-filter membership and read-only review snapshots for current traces."""
from contextlib import closing, contextmanager, ExitStack
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3
import zlib
from uuid import uuid4

from . import conversion_blocks as blocks
from .conversion_records import SOURCE, OutputRecords

from ThematicAtlases.runtime.contracts import REVIEW_SNAPSHOT_FORMAT, validate_trace
from ThematicAtlases.runtime.evidence import referenced_text
from ThematicAtlases.runtime.trace import _safe_path_component, atomic_text_output

ARTIFACT = "resume_review_progress.json"


def _roster_encoder(db, roster):
    @lru_cache(maxsize=1)
    def source(attempt, key, logical_id, include_payload=True):
        if attempt:
            return attempt, blocks.read_conversion(db, attempt)
        if not key or not logical_id:
            return None, None
        # A legacy inline row may since have moved into attempt history. Freeze
        # the matched logical attempt without changing that compatibility row.
        for table in ("checkpoint_items", "checkpoint_attempt_history"):
            for (raw,) in db.execute(f"SELECT payload FROM {table} WHERE stage='metadata_conversion' AND item_key=?", (key,)):
                if not raw:
                    continue
                value = json.loads(raw)
                if (value.get("attempt_id") or hashlib.sha256(raw.encode()).hexdigest()) != logical_id:
                    continue
                attempt = "inline-" + hashlib.sha256(raw.encode()).hexdigest()
                known = db.execute("SELECT 1 FROM main.checkpoint_streams WHERE attempt=? AND stream='layout' "
                                   "UNION ALL SELECT 1 FROM temp.checkpoint_streams WHERE attempt=? AND stream='layout'",
                                   (attempt, attempt)).fetchone()
                if not known:
                    fields = dict(value)
                    blocks.write_conversion(db, fields=fields, packages=fields.pop("packages", blocks.ABSENT),
                                            outcome=fields.pop("outcome", blocks.ABSENT),
                                            last_failure=fields.pop("last_failure", blocks.ABSENT),
                                            schema="temp", attempt=attempt)
                return attempt, value if include_payload else None
        return None, None

    def encode(ordinal, record):
        receipt = record.get("metadata_conversion")
        fields = dict(record)
        ref = None
        reference = fields.pop(SOURCE, None)
        keys = list(fields)
        if fields.get("metadata_alternatives"):
            fields["metadata_alternatives"] = OutputRecords(fields["metadata_alternatives"])
        if reference is not None:
            attempt = reference.attempt
            if attempt is None:
                attempt, _ = source(None, reference.key, reference.legacy_version, False)
            if not attempt:
                raise ValueError(f"Missing immutable review source for {reference.key}")
            ref = {"attempt": attempt, "index": reference.index, "receipt_keys": list(reference.receipt_keys)}
            fields["metadata_conversion"] = {}
            if reference.index is not None:
                if reference.canonical:
                    fields.pop("accession_metadata", None)
                else:
                    fields["accession_metadata"] = reference.package()
        elif isinstance(receipt, blocks.ConversionReceipt):
            attempt, payload = source(receipt.attempt, receipt.key, receipt.get("attempt_id"))
            if attempt:
                ref = {"attempt": attempt, "index": receipt.index}
                original = {k: v for k, v in payload.items() if k != "packages"}
                # Keep changed fields in the overlay, including a caller's edits or deletions.
                ref["receipt_keys"] = list(receipt)
                fields["metadata_conversion"] = {k: v for k, v in receipt.items() if k not in original or original[k] != v}
                if receipt.index is not None and "accession_metadata" in fields:
                    if fields["accession_metadata"] == payload["packages"][receipt.index]:
                        del fields["accession_metadata"]
        blocks.write_json(db, roster, f"accession/{ordinal}",
                          {"keys": keys, "fields": fields, "source": ref}, "temp")
    return encode


def _roster_record(db, ordinal, record, resources=None):
    if not record.startswith(b"TA2:"):
        return json.loads(zlib.decompress(record))
    envelope = blocks.read_json(db, record[4:].decode("ascii"), f"accession/{ordinal}")
    fields = envelope["fields"]
    ref = envelope["source"]
    if ref:
        attempt = ref["attempt"]
        receipt = (blocks.read_conversion(db, attempt, with_packages=False) if resources is None
                   else resources.enter_context(blocks.streaming_receipt(db, attempt)))
        changes = fields["metadata_conversion"]
        fields["metadata_conversion"] = {k: changes[k] if k in changes else receipt[k] for k in ref["receipt_keys"]}
        if "accession_metadata" in envelope["keys"] and "accession_metadata" not in fields:
            fields["accession_metadata"] = blocks.read_json(db, attempt, f"package/{ref['index']}")
    return {key: fields[key] for key in envelope["keys"]}


def _export_accessions(db):
    for ordinal, raw in db.execute("SELECT ordinal,record FROM review_accessions ORDER BY ordinal"):
        with ExitStack() as resources:
            yield ordinal, _roster_record(db, ordinal, raw, resources)


class ReviewSnapshot:
    def __init__(self, trace):
        self.trace = trace
        self.store = trace.checkpoint_store
        self.started = False

    @contextmanager
    def roster(self, publication_texts, checkpoint_key):
        """Capture accession envelopes during the ordinary review-context traversal."""
        self.store.prepare_block_format()
        with closing(sqlite3.connect(self.store.path, timeout=30)) as db, db:
            # Context extraction can be expensive. Stage private data without taking
            # the main database's writer lock away from active stage workers.
            db.execute("PRAGMA temp_store=FILE")
            blocks.create_tables(db, "temp")
            roster = "roster-" + uuid4().hex
            encode = _roster_encoder(db, roster)
            count = 0

            def observe(accessions):
                nonlocal count
                for accession in accessions:
                    encode(count, accession)
                    count += 1
                    yield accession

            yield observe
            for i, pub in enumerate(publication_texts.values()):
                blocks.write_json(db, roster, f"publication/{i}", {
                    k: None if k == "text" else v for k, v in pub.items() if k != "agentic_curator"
                }, "temp")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS review_accessions "
                       "(ordinal INTEGER PRIMARY KEY, record BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS review_publications "
                       "(ordinal INTEGER PRIMARY KEY, ref TEXT UNIQUE NOT NULL, "
                       "review_key TEXT NOT NULL, fields TEXT NOT NULL, input_hash TEXT)")
            previous = db.execute("SELECT value FROM checkpoint_meta WHERE key='review_roster_attempt'").fetchone()
            for table in ("checkpoint_blocks", "checkpoint_streams"):
                if previous:
                    db.execute(f"DELETE FROM main.{table} WHERE attempt=?", (json.loads(previous[0]),))
                db.execute(f"INSERT OR IGNORE INTO main.{table} SELECT * FROM temp.{table}")
            db.execute("DELETE FROM review_accessions")
            db.execute("DELETE FROM review_publications")
            db.executemany("INSERT INTO review_accessions VALUES (?, ?)",
                           ((i, b"TA2:" + roster.encode("ascii")) for i in range(count)))
            db.executemany("INSERT INTO review_publications(ordinal,ref,review_key,fields) VALUES (?,?,?,?)",
                           ((i, ref, checkpoint_key(ref), "TA2:" + roster) for i, ref in enumerate(publication_texts)))
            db.execute("INSERT OR REPLACE INTO checkpoint_meta VALUES ('review_roster_attempt',?)", (json.dumps(roster),))
            db.execute("INSERT OR REPLACE INTO checkpoint_meta VALUES ('review_snapshot_state', ?)",
                       (json.dumps("partial"),))
        self.started = True

    def bind_inputs(self, hashes):
        with closing(sqlite3.connect(self.store.path, timeout=30)) as db, db:
            db.executemany("UPDATE review_publications SET input_hash=? WHERE ref=?",
                           ((digest, ref) for ref, digest in hashes.items()))

    def defer(self, refs):
        if refs:
            with self.store._connection() as db:
                db.executemany("DELETE FROM review_publications WHERE ref=?", ((ref,) for ref in refs))

    def finish(self, accessions, publication_texts):
        self.store.set_meta("review_snapshot_state", "finished")
        if self.trace.debug_snapshots:
            self.trace.write(ARTIFACT, {"accessions": accessions, "publication_texts": publication_texts})


class _CheckpointReader:
    """Resolve one stage key on the exporter's already-open read transaction."""
    def __init__(self, db):
        self.db = db

    def get(self, stage, key):
        row = self.db.execute("SELECT status, payload FROM checkpoint_items WHERE stage=? AND item_key=?",
                              (stage, key)).fetchone()
        if row is not None:
            return {"status": row[0], "payload": json.loads(row[1]) if row[1] else {}}
        return None


def _reviewed_publications(db):
    from ThematicAtlases.filterer.review import REVIEW_CONTRACT_VERSION

    reader = _CheckpointReader(db)
    for ordinal, ref, key, fields, input_hash in db.execute(
        "SELECT ordinal, ref, review_key, fields, input_hash FROM review_publications ORDER BY ordinal"
    ):
        row = reader.get("thematic_review", key)
        if not input_hash or not row or row["status"] not in {"available", "terminal_error", "retryable_error"}:
            continue
        decision = row["payload"]
        if decision.get("input_hash") != input_hash:
            continue
        review = decision.get("review")
        if (decision.get("publication_ref") != ref or decision.get("review_contract_version") != REVIEW_CONTRACT_VERSION
                or not isinstance(review, dict) or review.get("review_input_hash") != input_hash):
            raise ValueError(f"Incompatible thematic review checkpoint for {ref}")
        pub = blocks.read_json(db, fields[4:], f"publication/{ordinal}") if fields.startswith("TA2:") else json.loads(fields)
        reference = decision.get("text_ref") or {}
        if reference.get("key") != (pub.get("checkpoint_key") or f"ref:{ref}"):
            raise ValueError(f"Mismatched evidence reference for {ref}")
        evidence = referenced_text(reader, reference)
        if evidence is None:
            raise ValueError(f"Missing or changed source evidence for {ref}")
        if "text" in pub:
            pub["text"] = evidence["text"]
        pub["agentic_curator"] = review
        yield ref, pub


def _write_entries(stream, entries, *, keyed=False):
    """Match the managed indent=2 representation while retaining only one row."""
    first = True
    count = 0
    for key, item in entries:
        stream.write("\n    " if first else ",\n    ")
        first = False
        if keyed:
            stream.write(json.dumps(key) + ": ")
        for part in json.JSONEncoder(indent=2).iterencode(item):
            stream.write(part.replace("\n", "\n    "))
        count += 1
    if count:
        stream.write("\n  ")
    return count


def _export_destination(directory, manifest, out):
    dest = Path(out).resolve()
    if dest.is_relative_to(directory) or any((p / "00_run_manifest.json").is_file() for p in dest.parents):
        raise ValueError("Choose an export destination outside managed trace directories")
    run_root = (manifest.get("runtime_provenance") or {}).get("run_directory")
    if run_root and dest.is_relative_to(Path(run_root).resolve()):
        raise ValueError("Choose an export destination outside the managed run directory")
    paths = [Path(manifest[k]).resolve() for k in
             ("atlas_out", "out", "harmonization_details_out", "unsupported_accessions_out") if manifest.get(k)]
    for path in paths:
        if dest in {path, path.with_suffix(".summary.json"), path.with_suffix(".unsupported_accessions.json")}:
            raise ValueError("Choose an export destination separate from managed atlas outputs")
    return dest


def export_review_snapshot(dev_out_dir, run_id, out):
    directory = (Path(dev_out_dir) / _safe_path_component(run_id, "run_id")).resolve()
    manifest = validate_trace(directory)
    if manifest.get("run_id") != run_id or manifest.get("review_snapshot_format") != REVIEW_SNAPSHOT_FORMAT:
        raise ValueError("Unsupported review snapshot format for this trace")
    dest = _export_destination(directory, manifest, out)
    uri = (directory / "atlas_run.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM run WHERE run_id=?", (run_id,)).fetchone() is None:
            raise ValueError("Checkpoint identity differs from the selected trace")
        state = db.execute("SELECT value FROM checkpoint_meta WHERE key='review_snapshot_state'").fetchone()
        status = json.loads(state[0]) if state else "not_started"
        if status == "external_filter":
            raise ValueError("The injected filter did not provide a checkpoint-backed pre-filter roster")
        if status not in {"not_started", "partial", "finished"}:
            raise ValueError("Unsupported review snapshot state")
        expected, recorded = None, 0
        with atomic_text_output(dest) as stream:
            stream.write('{\n  "accessions": [')
            if state:
                _write_entries(stream, _export_accessions(db))
            stream.write('],\n  "publication_texts": {')
            if state:
                expected = db.execute("SELECT count(*) FROM review_publications").fetchone()[0]
                recorded = _write_entries(stream, _reviewed_publications(db), keyed=True)
            if status == "finished" and recorded != expected:
                raise ValueError("Finished review roster disagrees with its committed decisions")
            stream.write("}\n}")
    return {"run_id": run_id, "state": status, "expected_papers": expected,
            "recorded_papers": recorded, "out": str(dest)}
