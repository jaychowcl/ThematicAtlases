from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from http.client import IncompleteRead
from contextlib import contextmanager, ExitStack

import fcntl
import requests
from . import conversion_blocks as blocks
from .metadata_recovery import has_provider_retry, has_packages, retryable_provider_issues, retry_at
from meta_standards_converter.helpers.request_helper import (
    HostRequestCooldownDeferred,
)
from urllib3.exceptions import ProtocolError
from meta_standards_converter.runtime_contracts import (
    ExecutionStatus,
    OperationStatusV2,
)


CHECKPOINT_STATUSES = {
    "pending",
    "available",
    "no_data",
    "retryable_error",
    "terminal_error",
}

STAGE_POLICIES = {
    "query_generation": "discovery", "search_queries": "discovery",
    "search_pages": "discovery", "datalinks": "discovery",
    "publication_text": "discovery", "pubmed_gds_links": "discovery",
    "gds_summaries": "discovery", "geo_resolution": "metadata",
    "metadata_conversion": "metadata", "thematic_review": "review",
    "harmonization": "harmonization",
}

from agentic_curator.contracts import HARMONIZATION_ERROR_STAGES

HARMONIZATION_RETRY_STAGES = HARMONIZATION_ERROR_STAGES


def degraded_harmonization_errors(item):
    if item.get('stage') != 'harmonization' or item.get('status') != 'available':
        return ()
    try:
        status = OperationStatusV2.from_dict((item.get('payload') or {})['status'])
    except (ValueError, TypeError, KeyError):
        return ()
    return status.errors if status.execution is ExecutionStatus.DEGRADED else ()


class ConversionCheckpointError(RuntimeError):
    """An accession's storage transaction failed and can be retried intact."""


class CheckpointItemLockTimeout(TimeoutError):
    """Report that another process retained an item lock past its deadline."""


class CheckpointStore:
    """Transactional, run-local storage for resumable workflow items."""

    SCHEMA_VERSION = 2

    def __init__(
        self,
        path: str | Path,
        *,
        default_item_lock_timeout_seconds: int | float | None = None,
    ):
        self.path = Path(path)
        from ThematicAtlases.runtime.contracts import validate_trace
        self._inline_trace = validate_trace(self.path.parent, required=False).get("workflow_checkpoint_contract") == "2.0"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.default_item_lock_timeout_seconds = self._validated_lock_timeout(
            default_item_lock_timeout_seconds
        )
        self._initialize()

    # Increment when the projection or compact summary semantics change.
    LEGACY_PROJECTION_VERSION = 1

    @staticmethod
    def _validated_lock_timeout(value: int | float | None):
        if (
            value is not None
            and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value < 0
            )
        ):
            raise ValueError("item lock timeout must be a non-negative number")
        return None if value is None else float(value)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS checkpoint_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoint_items (
                    stage TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT,
                    error TEXT,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    first_failed_at TEXT,
                    last_attempt_at TEXT,
                    error_type TEXT,
                    failure_category TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (stage, item_key)
                );
                CREATE TABLE IF NOT EXISTS review_study_links (
                    publication_ref TEXT NOT NULL, study_key TEXT NOT NULL,
                    PRIMARY KEY (publication_ref, study_key)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS checkpoint_legacy_projection (
                    item_key TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                    attempt TEXT, version INTEGER, summary TEXT, projection TEXT
                );
                CREATE INDEX IF NOT EXISTS checkpoint_items_stage_order
                    ON checkpoint_items(stage, ordinal, item_key);
                CREATE INDEX IF NOT EXISTS checkpoint_items_status_stage_order
                    ON checkpoint_items(status, stage, ordinal, item_key);
                CREATE TABLE IF NOT EXISTS checkpoint_attempt_history (
                    history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stage TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT,
                    error TEXT,
                    attempt_count INTEGER NOT NULL,
                    first_failed_at TEXT,
                    last_attempt_at TEXT,
                    error_type TEXT,
                    failure_category TEXT,
                    replaced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS checkpoint_history_stage_item_order
                    ON checkpoint_attempt_history(stage, item_key, history_id);
                """
            )
            for operation, key in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
                connection.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS reset_legacy_projection_{operation}
                    AFTER {operation} ON checkpoint_items WHEN {key}.stage='metadata_conversion'
                    BEGIN
                        INSERT INTO checkpoint_legacy_projection(item_key,generation) VALUES ({key}.item_key,1)
                        ON CONFLICT(item_key) DO UPDATE SET generation=generation+1,
                            attempt=NULL, version=NULL, summary=NULL, projection=NULL;
                    END""")
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(checkpoint_items)")
            }
            additions = {
                "attempt_count": "INTEGER NOT NULL DEFAULT 0",
                "first_failed_at": "TEXT",
                "last_attempt_at": "TEXT",
                "error_type": "TEXT",
                "failure_category": "TEXT",
            }
            for name, definition in additions.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE checkpoint_items ADD COLUMN {name} {definition}"
                    )
            connection.execute(
                "INSERT OR IGNORE INTO checkpoint_meta(key, value) VALUES (?, ?)",
                ("schema_version", json.dumps(self.SCHEMA_VERSION)),
            )
            connection.execute(
                "UPDATE checkpoint_meta SET value = ? WHERE key = ?",
                (json.dumps(self.SCHEMA_VERSION), "schema_version"),
            )
            blocks.create_tables(connection)
            self._initialize_atlas_projection(connection)

    @staticmethod
    def _initialize_atlas_projection(connection: sqlite3.Connection) -> None:
        """Project the compatibility checkpoint API into normalized v1 rows."""
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if not {"run", "work_items", "attempts"} <= tables:
            return
        run_count = int(connection.execute("SELECT COUNT(*) FROM run").fetchone()[0])
        if run_count != 1:
            raise ValueError(
                "Atlas checkpoint compatibility requires exactly one run per database"
            )
        connection.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS checkpoint_item_normalized_insert
            AFTER INSERT ON checkpoint_items
            BEGIN
                INSERT OR IGNORE INTO work_items(
                    run_id, stage, source_type, source_key, source_ordinal,
                    status, payload_json, error_summary, attempt_count,
                    first_failed_at, last_attempt_at, error_type,
                    retry_classification
                )
                SELECT run_id, NEW.stage, 'checkpoint', NEW.item_key,
                       NEW.ordinal, NEW.status, NEW.payload, NEW.error,
                       NEW.attempt_count, NEW.first_failed_at,
                       NEW.last_attempt_at, NEW.error_type,
                       NEW.failure_category
                FROM run LIMIT 1;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_item_normalized_update
            AFTER UPDATE ON checkpoint_items
            BEGIN
                UPDATE work_items
                SET source_ordinal=NEW.ordinal,
                    status=NEW.status,
                    payload_json=NEW.payload,
                    error_summary=NEW.error,
                    attempt_count=NEW.attempt_count,
                    first_failed_at=NEW.first_failed_at,
                    last_attempt_at=NEW.last_attempt_at,
                    error_type=NEW.error_type,
                    retry_classification=NEW.failure_category
                WHERE run_id=(SELECT run_id FROM run LIMIT 1)
                  AND stage=NEW.stage
                  AND source_type='checkpoint'
                  AND source_key=NEW.item_key;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_item_normalized_delete
            AFTER DELETE ON checkpoint_items
            BEGIN
                DELETE FROM work_items
                WHERE run_id=(SELECT run_id FROM run LIMIT 1)
                  AND stage=OLD.stage
                  AND source_type='checkpoint'
                  AND source_key=OLD.item_key;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_history_normalized_insert
            AFTER INSERT ON checkpoint_attempt_history
            BEGIN
                INSERT INTO attempts(
                    work_item_id, attempt_number, outcome,
                    retry_classification, error_summary, payload_json,
                    error_type
                )
                SELECT work_item_id,
                       (SELECT COALESCE(MAX(attempt_number), 0) + 1
                        FROM attempts AS prior
                        WHERE prior.work_item_id=work_items.work_item_id),
                       NEW.status, NEW.failure_category, NEW.error,
                       NEW.payload, NEW.error_type
                FROM work_items
                WHERE run_id=(SELECT run_id FROM run LIMIT 1)
                  AND stage=NEW.stage
                  AND source_type='checkpoint'
                  AND source_key=NEW.item_key;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_meta_normalized_insert
            AFTER INSERT ON checkpoint_meta
            BEGIN
                INSERT OR REPLACE INTO run_metadata(run_id, key, value_json)
                SELECT run_id, NEW.key, NEW.value FROM run LIMIT 1;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_meta_normalized_update
            AFTER UPDATE ON checkpoint_meta
            BEGIN
                UPDATE run_metadata
                SET value_json=NEW.value
                WHERE run_id=(SELECT run_id FROM run LIMIT 1)
                  AND key=NEW.key;
            END;

            CREATE TRIGGER IF NOT EXISTS checkpoint_meta_normalized_delete
            AFTER DELETE ON checkpoint_meta
            BEGIN
                DELETE FROM run_metadata
                WHERE run_id=(SELECT run_id FROM run LIMIT 1)
                  AND key=OLD.key;
            END;
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO work_items(
                run_id, stage, source_type, source_key, source_ordinal,
                status, payload_json, error_summary, attempt_count,
                first_failed_at, last_attempt_at, error_type,
                retry_classification
            )
            SELECT run.run_id, item.stage, 'checkpoint', item.item_key,
                   item.ordinal, item.status, item.payload, item.error,
                   item.attempt_count, item.first_failed_at,
                   item.last_attempt_at, item.error_type,
                   item.failure_category
            FROM checkpoint_items AS item CROSS JOIN run
            WHERE NOT EXISTS (SELECT 1 FROM work_items AS existing
                WHERE existing.run_id=run.run_id AND existing.stage=item.stage
                  AND existing.source_type='checkpoint' AND existing.source_key=item.item_key)
            """
        )
        connection.execute(
            """
            INSERT OR REPLACE INTO run_metadata(run_id, key, value_json)
            SELECT run.run_id, meta.key, meta.value
            FROM checkpoint_meta AS meta CROSS JOIN run
            """
        )

    @staticmethod
    def _json(value) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    def set_meta(self, key: str, value) -> None:
        with self._lock, self._connection() as connection:
            if key == "pipeline_position" and connection.execute("SELECT 1 FROM sqlite_master WHERE name='run_metadata'").fetchone():
                current = connection.execute("SELECT value_json FROM run_metadata WHERE key=?", (key,)).fetchone()
                merged = {**(json.loads(current[0]) if current else {}), **value}
                connection.execute("INSERT INTO run_metadata(run_id,key,value_json) SELECT run_id,?,? FROM run WHERE 1 ON CONFLICT(run_id,key) DO UPDATE SET value_json=excluded.value_json", (key, self._json(merged)))
                return
            if key == "pipeline_position":
                row = connection.execute("SELECT value FROM checkpoint_meta WHERE key=?", (key,)).fetchone()
                value = {**(json.loads(row[0]) if row else {}), **value}
            connection.execute(
                """
                INSERT INTO checkpoint_meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, self._json(value)),
            )

    def get_meta_json(self, key: str) -> str | None:
        with self._lock, self._connection() as connection:
            if key == "pipeline_position" and connection.execute("SELECT 1 FROM sqlite_master WHERE name='run_metadata'").fetchone():
                row = connection.execute("SELECT value_json FROM run_metadata WHERE key=?", (key,)).fetchone()
                return None if row is None else str(row[0])
            row = connection.execute(
                "SELECT value FROM checkpoint_meta WHERE key = ?", (key,)
            ).fetchone()
        return None if row is None else str(row["value"])

    def get_meta(self, key: str, default=None):
        value = self.get_meta_json(key)
        return default if value is None else json.loads(value)

    def stage_counts(self) -> dict[str, int]:
        """Return durable item counts for every stage present in the trace."""

        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT stage, COUNT(*) AS item_count "
                "FROM checkpoint_items GROUP BY stage ORDER BY stage"
            ).fetchall()
        return {str(row["stage"]): int(row["item_count"]) for row in rows}

    def stage_status_counts(self) -> dict[str, dict[str, int]]:
        """Return durable status counts grouped by checkpoint stage."""

        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT stage, status, COUNT(*) AS item_count "
                "FROM checkpoint_items GROUP BY stage, status "
                "ORDER BY stage, status"
            ).fetchall()
        result: dict[str, dict[str, int]] = {}
        for row in rows:
            result.setdefault(str(row["stage"]), {})[
                str(row["status"])
            ] = int(row["item_count"])
        return result

    def validate_fingerprint(self, configuration: dict) -> None:
        normalized = self._json(configuration)
        fingerprint = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        existing = self.get_meta("run_fingerprint")
        if existing is None:
            self.set_meta(
                "run_fingerprint",
                {"sha256": fingerprint, "configuration": configuration},
            )
            return
        if existing.get("sha256") != fingerprint:
            from ThematicAtlases.runtime.configuration import workflow_configuration
            manifest_path = self.path.parent / "00_run_manifest.json"
            manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
            if workflow_configuration(existing['configuration'], manifest=manifest) == workflow_configuration(configuration):
                return
            raise ValueError(
                "checkpoint configuration does not match the requested workflow"
            )

    def amend_fingerprint(
        self,
        configuration: dict,
        *,
        amendment_id: str,
        metadata: dict | None = None,
    ) -> dict:
        """Replace a run fingerprint while retaining an atomic audit history."""
        if not amendment_id.strip():
            raise ValueError("amendment_id must not be blank")
        normalized = self._json(configuration)
        replacement = {
            "sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
            "configuration": configuration,
        }
        with self._lock, self._connection() as connection:
            fingerprint_row = connection.execute(
                "SELECT value FROM checkpoint_meta WHERE key = ?",
                ("run_fingerprint",),
            ).fetchone()
            if fingerprint_row is None:
                raise ValueError("run fingerprint must exist before it can be amended")
            previous = json.loads(fingerprint_row["value"])
            history_row = connection.execute(
                "SELECT value FROM checkpoint_meta WHERE key = ?",
                ("run_configuration_amendments",),
            ).fetchone()
            history = [] if history_row is None else json.loads(history_row["value"])
            existing = next(
                (
                    item
                    for item in history
                    if item.get("amendment_id") == amendment_id
                ),
                None,
            )
            if existing is not None:
                if existing.get("replacement", {}).get("sha256") != replacement["sha256"]:
                    raise ValueError(
                        "amendment_id already exists with a different configuration"
                    )
                if previous.get("sha256") == replacement["sha256"]:
                    return existing["previous"]
                # A previously used configuration can become active again.
                # Retain the first amendment and record this new transition.
                metadata = {**(metadata or {}), "reactivation_of": amendment_id}
                amendment_id = f"{amendment_id}-activation-{len(history) + 1}"

            amendment = {
                "amendment_id": amendment_id,
                "metadata": metadata or {},
                "previous": previous,
                "replacement": replacement,
            }
            history.append(amendment)
            connection.execute(
                "UPDATE checkpoint_meta SET value = ? WHERE key = ?",
                (self._json(replacement), "run_fingerprint"),
            )
            connection.execute(
                """
                INSERT INTO checkpoint_meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                ("run_configuration_amendments", self._json(history)),
            )
        return previous

    def put(
        self,
        stage: str,
        key: str,
        ordinal: int,
        status: str,
        payload=None,
        error: str | None = None,
        error_type: str | None = None,
        failure_category: str | None = None,
    ) -> None:
        if status not in CHECKPOINT_STATUSES:
            raise ValueError(f"unsupported checkpoint status: {status!r}")
        if stage == "metadata_conversion" and isinstance(payload, dict):
            fields = dict(payload)
            self.put_conversion(key, ordinal, status, packages=fields.pop("packages", blocks.ABSENT),
                                outcome=fields.pop("outcome", blocks.ABSENT),
                                last_failure=fields.pop("last_failure", blocks.ABSENT), fields=fields,
                                error=error, error_type=error_type, failure_category=failure_category)
            return
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._put_row(connection, stage, key, ordinal, status,
                          None if payload is None else self._json(payload), error, error_type, failure_category)

    def prepare_block_format(self):
        if self._inline_trace:
            from .contracts import prepare_block_format
            prepare_block_format(self.path.parent)
            self._inline_trace = False

    def put_conversion(self, key, ordinal, status, *, packages, fields, package_headers=None, outcome=blocks.ABSENT,
                       last_failure=blocks.ABSENT, provenance=blocks.ABSENT, storage_attempt=None, expected_attempt=None, error=None,
                       error_type=None, failure_category=None):
        if status not in CHECKPOINT_STATUSES:
            raise ValueError(f"unsupported checkpoint status: {status!r}")
        self.prepare_block_format()
        if provenance is not blocks.ABSENT:
            fields = {**fields, "provenance": provenance}
        try:
            with self._lock, self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if expected_attempt is not None:
                    current = db.execute("SELECT i.payload, p.attempt FROM checkpoint_items i "
                        "LEFT JOIN checkpoint_legacy_projection p ON p.item_key=i.item_key AND p.version=? "
                        "WHERE i.stage='metadata_conversion' AND i.item_key=?", (self.LEGACY_PROJECTION_VERSION,key)).fetchone()
                    actual = None
                    if current:
                        if current[1]:
                            actual = current[1]
                        else:
                            value = json.loads(current[0] or '{}')
                            actual = value.get('attempt') or value.get('attempt_id') or hashlib.sha256((current[0] or 'null').encode()).hexdigest()
                    if actual != expected_attempt:
                        raise ValueError('The source conversion attempt has been superseded')
                marker = blocks.write_conversion(db, packages=packages, fields=fields, outcome=outcome,
                                                 last_failure=last_failure, package_headers=package_headers,
                                                 attempt=storage_attempt)
                if marker['has_provider_retry']:
                    from .ena_repairs import register
                    register(db,key,marker,packages)
                columns = {"error": error, "error_type": error_type, "failure_category": failure_category}
                for name, value in columns.items():
                    if isinstance(value, str) and len(value) > blocks.BLOCK_SIZE // 4:
                        blocks.write_json(db, marker["attempt"], name, value)
                        columns[name] = f"checkpoint:{marker['attempt']}/{name}"
                        marker.setdefault("external_columns", []).append(name)
                self._put_row(db, "metadata_conversion", key, ordinal, status, self._json(marker),
                              collection_inputs=(packages, outcome) if outcome is not blocks.ABSENT and isinstance(packages,(tuple,list)) else None, **columns)
            return marker["attempt"]
        except (sqlite3.Error, ValueError, TypeError, OSError) as exc:
            raise ConversionCheckpointError(f"Failed to checkpoint metadata conversion {key}: {exc}") from exc

    @staticmethod
    def _put_row(connection, stage, key, ordinal, status, payload_json, error, error_type, failure_category, *, collection_inputs=None):
        previous = connection.execute(
            "SELECT attempt_count,first_failed_at FROM checkpoint_items WHERE stage=? AND item_key=?",
            (stage, key),
        ).fetchone()
        if previous is not None:
            connection.execute(
                """INSERT INTO checkpoint_attempt_history(
                       stage,item_key,ordinal,status,payload,error,attempt_count,first_failed_at,
                       last_attempt_at,error_type,failure_category)
                   SELECT stage,item_key,ordinal,status,payload,error,attempt_count,first_failed_at,
                          last_attempt_at,error_type,failure_category FROM checkpoint_items
                   WHERE stage=? AND item_key=?""", (stage, key))
        failed = status in {"retryable_error", "terminal_error"}
        prior_attempts = 0 if previous is None else previous["attempt_count"]
        attempt_count = prior_attempts + (1 if failed else 0)
        first_failed_at = (
            previous["first_failed_at"] if previous is not None else None
        )
        connection.execute(
            """
            INSERT INTO checkpoint_items(
                stage, item_key, ordinal, status, payload, error,
                attempt_count, first_failed_at, last_attempt_at,
                error_type, failure_category, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE ? END,
                CURRENT_TIMESTAMP, ?, ?, CURRENT_TIMESTAMP
            )
            ON CONFLICT(stage, item_key) DO UPDATE SET
                ordinal=excluded.ordinal,
                status=excluded.status,
                payload=excluded.payload,
                error=excluded.error,
                attempt_count=excluded.attempt_count,
                first_failed_at=COALESCE(
                    checkpoint_items.first_failed_at,
                    excluded.first_failed_at
                ),
                last_attempt_at=excluded.last_attempt_at,
                error_type=excluded.error_type,
                failure_category=excluded.failure_category,
                updated_at=CURRENT_TIMESTAMP
            """,
            (
                stage,
                key,
                ordinal,
                status,
                payload_json,
                error,
                attempt_count,
                failed,
                first_failed_at,
                error_type,
                failure_category,
            ),
        )

        if stage == "metadata_conversion":
            from . import collection_evidence
            if collection_evidence.enabled(connection):
                collection_evidence.schema(connection)
                identity, result = collection_evidence.compute(connection, key, provided=collection_inputs)
                collection_evidence.record(connection, key, identity, result)

    def get(self, stage: str, key: str, *, summary=False) -> dict | None:
        if summary and stage == "metadata_conversion":
            return self._conversion_summary(key)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM checkpoint_items WHERE stage = ? AND item_key = ?
                """,
                (stage, key),
            ).fetchone()
            return None if row is None else self._item(row, connection, summary=summary)

    def _conversion_summary(self, key):
        with self._connection() as db:
            db.execute("BEGIN")
            cached = db.execute("SELECT generation,version,summary FROM checkpoint_legacy_projection WHERE item_key=?", (key,)).fetchone()
            if cached and cached["version"] == self.LEGACY_PROJECTION_VERSION and cached["summary"]:
                from .collection_evidence import attach
                return attach(db, json.loads(cached["summary"]))
            generation = cached["generation"] if cached else 0
            row = db.execute("SELECT * FROM checkpoint_items WHERE stage='metadata_conversion' AND item_key=?", (key,)).fetchone()
            if row is None:
                return None
            item = self._item(row, db, summary=True)
            from .collection_evidence import attach
            result = attach(db, dict(item))
        if item.get("legacy_version"):
            with self._connection() as db:
                # A concurrent import/retry changes the generation, including replacement under the same key.
                db.execute("""INSERT INTO checkpoint_legacy_projection(item_key,generation,attempt,version,summary)
                              VALUES (?,?,?,?,?) ON CONFLICT(item_key) DO UPDATE SET
                              attempt=excluded.attempt, version=excluded.version, summary=excluded.summary,
                              projection=CASE WHEN version=excluded.version AND attempt=excluded.attempt THEN projection END
                              WHERE generation=excluded.generation""",
                           (key, generation, item["legacy_version"], self.LEGACY_PROJECTION_VERSION, self._json(item)))
        return result

    def legacy_projection(self, key, attempt):
        with self._connection() as db:
            row = db.execute("""SELECT generation,projection FROM checkpoint_legacy_projection
                                WHERE item_key=? AND attempt=? AND version=?""",
                             (key, attempt, self.LEGACY_PROJECTION_VERSION)).fetchone()
        return (row[0], json.loads(row[1]) if row[1] else None) if row else (None, None)

    def save_legacy_projection(self, key, attempt, generation, value):
        with self._connection() as db:
            db.execute("""UPDATE checkpoint_legacy_projection SET projection=?
                          WHERE item_key=? AND attempt=? AND generation=? AND version=?""",
                       (self._json(value), key, attempt, generation, self.LEGACY_PROJECTION_VERSION))

    def items(self, stage: str, *, summary=False) -> list[dict]:
        if stage == "metadata_conversion" and summary:
            # Triggers invalidate cached summaries atomically with a replacement.
            # Keep keys, cached summaries and misses in a single read snapshot.
            with self._connection() as db:
                db.execute("BEGIN")
                rows = db.execute("""
                    SELECT i.item_key, p.summary FROM checkpoint_items AS i
                    LEFT JOIN checkpoint_legacy_projection AS p
                      ON p.item_key=i.item_key AND p.version=?
                    WHERE i.stage=? ORDER BY i.ordinal, i.item_key
                """, (self.LEGACY_PROJECTION_VERSION, stage))
                summaries = []
                for key, cached in rows:
                    if cached:
                        summaries.append(json.loads(cached))
                    else:
                        row = db.execute("SELECT * FROM checkpoint_items WHERE stage=? AND item_key=?",
                                         (stage, key)).fetchone()
                        summaries.append(self._item(row, db, summary=True))
                from . import collection_evidence
                if collection_evidence.enabled(db):
                    for item in summaries:
                        collection_evidence.attach(db, item)
                return summaries
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM checkpoint_items WHERE stage = ?
                ORDER BY ordinal, item_key
                """,
                (stage,),
            )
            return [self._item(row, connection, summary=summary) for row in rows]

    def replace_review_study_links(self, links):
        with self._connection() as db:
            db.execute("DELETE FROM review_study_links")
            db.executemany("INSERT INTO review_study_links VALUES (?,?)",
                           ((ref, key) for ref, keys in links.items() for key in keys))

    def review_study_links(self, refs):
        refs = list(dict.fromkeys(refs))
        links = {}
        with self._connection() as db:
            db.execute("BEGIN")
            for start in range(0, len(refs), 256):
                group = refs[start:start + 256]
                marks = ",".join("?" for _ in group)
                for ref, key in db.execute(
                    f"SELECT publication_ref, study_key FROM review_study_links WHERE publication_ref IN ({marks})", group
                ):
                    links.setdefault(ref, set()).add(key)
        return links

    def item_states(self, stage, keys):
        """Read bounded scheduling fields in caller order, omitting absent keys."""
        ordered = list(dict.fromkeys(keys))
        fields = {
            "publication_text": "json_extract(payload,'$.next_retry_at') AS retry_at, "
                                "json_extract(payload,'$.extraction_complete') AS extraction_complete, "
                                "json_extract(payload,'$.extraction_enabled') AS extraction_enabled, "
                                "length(json_extract(payload,'$.publication.text')) AS text_chars, "
                                "json_extract(payload,'$.publication.full_text_status') AS full_text_status, "
                                "(json_extract(payload,'$.publication.text_source')='abstractText' AND "
                                "length(trim(json_extract(payload,'$.publication.text')))>0) AS usable_abstract",
            "pubmed_gds_links": "json_extract(payload,'$.target_uids') AS target_uids",
            "geo_resolution": "json_extract(payload,'$.gse_accession') AS gse_accession, "
                              "json_extract(payload,'$.gse_accessions') AS gse_accessions",
            "species_screen": ", ".join(f"json_extract(payload,'$.{k}') AS {k}" for k in
                                        ("policy", "required_sample_taxon", "source_sha256", "disposition")),
        }.get(stage)
        columns = "item_key,status,error_type,ordinal" + ("," + fields if fields else "")
        found = {}
        with self._connection() as connection:
            connection.execute("BEGIN")
            for start in range(0, len(ordered), 256):
                chunk = ordered[start:start + 256]
                marks = ",".join("?" for _ in chunk)
                for row in connection.execute(
                    f"SELECT {columns} FROM checkpoint_items WHERE stage=? AND item_key IN ({marks})",
                    [stage, *chunk],
                ):
                    state = dict(row)
                    if stage == "pubmed_gds_links":
                        state["target_uids"] = json.loads(state["target_uids"] or "[]")
                    if stage == "geo_resolution":
                        state["gse_accessions"] = json.loads(state["gse_accessions"] or "[]")
                    found[state.pop("item_key")] = state
        return {key: found[key] for key in ordered if key in found}

    def publication_text_batch(self, keys):
        """Read one bounded group of text receipts for immutable reuse candidates."""
        keys = list(dict.fromkeys(keys))
        if len(keys) > 16:
            raise ValueError("publication text batches are limited to 16 keys")
        if not keys:
            return {}
        marks = ",".join("?" for _ in keys)
        with self._connection() as db:
            rows = db.execute(f"SELECT * FROM checkpoint_items WHERE stage='publication_text' AND item_key IN ({marks})", keys)
            found = {row["item_key"]: self._item(row, db) for row in rows}
        return {key: found[key] for key in keys if key in found}

    def discovery_items(self, stage):
        """Project stored discovery links without loading whole publication texts."""
        field = {"datalinks": "rows", "publication_text": "records"}[stage]
        with self._connection() as connection:
            for row in connection.execute(
                f"SELECT item_key,status,json_extract(payload,'$.{field}') FROM checkpoint_items "
                "WHERE stage=? ORDER BY ordinal,item_key", (stage,),
            ):
                yield {"key": row[0], "status": row[1], "payload": {field: json.loads(row[2] or "[]")}}

    def settled_publication_text_keys(self) -> set[str]:
        """Read the covering status index without loading stored article bodies."""
        with self._lock, self._connection() as connection:
            return {row[0] for row in connection.execute(
                "SELECT item_key FROM checkpoint_items WHERE stage='publication_text' "
                "AND status IN ('available','no_data')"
            )}

    def has_retryable(self, stage: str | None = None) -> bool:
        query = "SELECT 1 FROM checkpoint_items WHERE status = 'retryable_error'"
        params: tuple = ()
        if stage is not None:
            query += " AND stage = ?"
            params = (stage,)
        query += " LIMIT 1"
        with self._lock, self._connection() as connection:
            return connection.execute(query, params).fetchone() is not None

    def _has_statuses(
        self,
        statuses: set[str],
        stage: str | None = None,
    ) -> bool:
        placeholders = ", ".join("?" for _ in statuses)
        query = f"SELECT 1 FROM checkpoint_items WHERE status IN ({placeholders})"
        params: tuple = tuple(sorted(statuses))
        if stage is not None:
            query += " AND stage = ?"
            params += (stage,)
        query += " LIMIT 1"
        with self._lock, self._connection() as connection:
            return connection.execute(query, params).fetchone() is not None

    def has_actionable(self, stage: str | None = None) -> bool:
        """Return whether resume can automatically attempt pending or transient work."""
        with self._connection() as db:
            due = db.execute("""
                SELECT 1 FROM checkpoint_items WHERE (? IS NULL OR stage=?)
                  AND (status='pending' OR (status='retryable_error' AND
                       (stage!='publication_text' OR coalesce(json_extract(payload,'$.next_retry_at'),0)<=?)))
                LIMIT 1
            """, (stage, stage, time.time())).fetchone()
        return due is not None or (
            stage in {None, "metadata_conversion"} and any(has_provider_retry(i) and retry_at(i) <= time.time()
            for i in self.items("metadata_conversion", summary=True)))


    def has_incomplete(self, stage: str | None = None) -> bool:
        """Return whether any automatic or explicitly retried work remains."""
        return self._has_statuses(
            {"pending", "retryable_error", "terminal_error"}, stage
        ) or (stage in {None, 'metadata_conversion'} and any(has_provider_retry(i)
            for i in self.items('metadata_conversion', summary=True)))

    def has_retryable_boundary(self, boundary: str) -> bool:
        stages = [
            stage for stage, stage_boundary in STAGE_POLICIES.items()
            if stage_boundary == boundary
        ]
        return any(self.has_retryable(stage) for stage in stages)

    def has_actionable_boundary(self, boundary: str) -> bool:
        stages = [
            stage for stage, stage_boundary in STAGE_POLICIES.items()
            if stage_boundary == boundary
        ]
        return any(self.has_actionable(stage) for stage in stages)

    def has_incomplete_boundary(self, boundary: str) -> bool:
        stages = [
            stage for stage, stage_boundary in STAGE_POLICIES.items()
            if stage_boundary == boundary
        ]
        return any(self.has_incomplete(stage) for stage in stages)

    def retry_report(self) -> dict:
        """Summarize automatic resume work and terminal items needing selection."""
        automatic_statuses = {"pending", "retryable_error"}
        report = {
            "requires_retry": False,
            "automatic_retry_count": 0,
            "manual_retry_count": 0,
            "stages": {},
        }
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM checkpoint_items
                WHERE status IN ('pending', 'retryable_error', 'terminal_error') OR stage IN ('metadata_conversion', 'harmonization')
                ORDER BY stage, ordinal, item_key
                """
            )
            for row in rows:
                item = self._item(row, connection, summary=True, report=True)
                issues = retryable_provider_issues(item) if item['stage'] == 'metadata_conversion' else []
                if item['status'] not in {'pending', 'retryable_error', 'terminal_error'} and not issues and not degraded_harmonization_errors(item):
                    continue
                stage_report = report["stages"].setdefault(
                    item["stage"], {"counts": {}, "automatic": [], "manual": []}
                )
                status = item["status"]
                stage_report["counts"][status] = stage_report["counts"].get(status, 0) + 1
                detail = {
                    key: item[key]
                    for key in (
                        "key", "status", "attempt_count", "error",
                        "error_type", "failure_category",
                    )
                }
                if degraded_harmonization_errors(item):
                    detail["errors"] = [error.to_dict() for error in degraded_harmonization_errors(item)]
                retained_conversion = item["stage"] == "metadata_conversion" and has_packages(item) and item.get("error_type") != "ManualRetry"
                if issues:
                    detail['provider_issues'] = issues
                    detail['next_retry_at'] = retry_at(item) or None
                    detail['deferred'] = retry_at(item) > time.time()
                if issues or (status in automatic_statuses and not retained_conversion):
                    stage_report["automatic"].append(detail)
                    report["automatic_retry_count"] += 1
                else:
                    stage_report["manual"].append(detail)
                    report["manual_retry_count"] += 1
        report["requires_retry"] = bool(
            report["automatic_retry_count"] or report["manual_retry_count"]
        )
        return report

    def history(self, stage: str, key: str) -> list[dict]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM checkpoint_attempt_history
                WHERE stage = ? AND item_key = ?
                ORDER BY history_id
                """,
                (stage, key),
            )
            return [self._item(row, connection) for row in rows]

    def request_retries(
        self,
        *,
        stages=(),
        items: dict[str, list[str]] | None = None,
        degraded_stages=(),
    ) -> int:
        """Requeue explicitly selected terminal or degraded work items."""
        selected: dict[tuple[str, str], dict] = {}
        for stage in stages:
            if stage not in STAGE_POLICIES:
                raise ValueError(f"unknown checkpoint stage: {stage!r}")
            for item in self.items(stage, summary=True):
                if item["status"] == "terminal_error":
                    selected[(stage, item["key"])] = item
        for stage, keys in (items or {}).items():
            if stage not in STAGE_POLICIES:
                raise ValueError(f"unknown checkpoint stage: {stage!r}")
            for key in keys:
                item = self.get(stage, key, summary=True)
                if item is None:
                    raise ValueError(
                        f"checkpoint item was not found: {stage}:{key}"
                    )
                partial_conversion = stage == "metadata_conversion" and item["status"] == "available" and (item.get("payload") or {}).get("outcome", {}).get("completeness") == "partial"
                if item["status"] not in {"terminal_error", "retryable_error"} and not partial_conversion and not degraded_harmonization_errors(item):
                    raise ValueError(
                        f"checkpoint item is not failed: {stage}:{key}"
                    )
                selected[(stage, key)] = item
        requested_degraded = {str(value) for value in degraded_stages}
        for stage in requested_degraded:
            if stage not in HARMONIZATION_RETRY_STAGES:
                raise ValueError(f"unknown degraded harmonization stage: {stage!r}")
        if requested_degraded:
            for item in self.items("harmonization"):
                payload = item.get("payload") or {}
                try:
                    status = OperationStatusV2.from_dict(payload.get("status", {}))
                except (KeyError, TypeError, ValueError):
                    continue
                observed = (
                    {error.stage for error in status.errors if error.stage}
                    if status.execution is ExecutionStatus.DEGRADED
                    else set()
                )
                if item["status"] == "available" and observed & requested_degraded:
                    selected[("harmonization", item["key"])] = item
        if (stages or items or degraded_stages) and not selected:
            raise ValueError("retry selection did not match any eligible items")
        with self._lock, self._connection() as connection:
            for stage, key in selected:
                connection.execute(
                    """
                    INSERT INTO checkpoint_attempt_history(
                        stage, item_key, ordinal, status, payload, error,
                        attempt_count, first_failed_at, last_attempt_at,
                        error_type, failure_category
                    )
                    SELECT stage, item_key, ordinal, status, payload, error,
                           attempt_count, first_failed_at, last_attempt_at,
                           error_type, failure_category
                    FROM checkpoint_items
                    WHERE stage = ? AND item_key = ?
                    """,
                    (stage, key),
                )
                connection.execute(
                    """
                    UPDATE checkpoint_items
                    SET status = 'retryable_error',
                        error = 'operator requested retry',
                        attempt_count = attempt_count + 1,
                        first_failed_at = COALESCE(
                            first_failed_at, CURRENT_TIMESTAMP
                        ),
                        last_attempt_at = CURRENT_TIMESTAMP,
                        error_type = 'ManualRetry',
                        failure_category = 'manual_retry',
                        updated_at = CURRENT_TIMESTAMP
                    WHERE stage = ? AND item_key = ?
                    """,
                    (stage, key),
                )
        return len(selected)

    def archive_stage(
        self,
        stage: str,
        archive_path: str | Path,
        *,
        archive_id: str,
        metadata: dict | None = None,
    ) -> dict:
        """Atomically move one checkpoint stage into a comparison archive."""
        return self._archive_checkpoint_items(
            stage,
            None,
            archive_path,
            archive_id=archive_id,
            metadata=metadata,
        )

    def archive_items(
        self,
        stage: str,
        item_keys: list[str] | tuple[str, ...] | set[str],
        archive_path: str | Path,
        *,
        archive_id: str,
        metadata: dict | None = None,
    ) -> dict:
        """Atomically move selected keys from one stage into an archive."""
        normalized_keys = sorted(
            {str(value).strip() for value in item_keys if str(value).strip()}
        )
        if not normalized_keys:
            raise ValueError("item_keys must contain at least one non-empty key")
        return self._archive_checkpoint_items(
            stage,
            normalized_keys,
            archive_path,
            archive_id=archive_id,
            metadata=metadata,
        )

    def _archive_checkpoint_items(
        self,
        stage: str,
        item_keys: list[str] | None,
        archive_path: str | Path,
        *,
        archive_id: str,
        metadata: dict | None,
    ) -> dict:
        normalized_stage = str(stage).strip()
        normalized_archive_id = str(archive_id).strip()
        if not normalized_stage:
            raise ValueError("stage must be non-empty")
        if not normalized_archive_id:
            raise ValueError("archive_id must be non-empty")

        destination = Path(archive_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.resolve() == self.path.resolve():
            raise ValueError("archive database must differ from the live database")

        metadata_json = self._json(metadata or {})
        with self._lock:
            connection = self._connect()
            attached = False
            try:
                connection.execute(
                    "ATTACH DATABASE ? AS checkpoint_archive",
                    (str(destination),),
                )
                attached = True
                connection.execute("BEGIN IMMEDIATE")
                if item_keys is not None:
                    connection.execute(
                        "CREATE TEMP TABLE selected_archive_keys(item_key TEXT PRIMARY KEY)"
                    )
                    connection.executemany(
                        "INSERT INTO selected_archive_keys(item_key) VALUES (?)",
                        ((value,) for value in item_keys),
                    )
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS checkpoint_archive.checkpoint_archive_meta (
                        archive_id TEXT PRIMARY KEY,
                        source_path TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        item_count INTEGER NOT NULL,
                        metadata TEXT NOT NULL,
                        archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    CREATE TABLE IF NOT EXISTS checkpoint_archive.checkpoint_archive_items (
                        archive_id TEXT NOT NULL,
                        stage TEXT NOT NULL,
                        item_key TEXT NOT NULL,
                        ordinal INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        payload TEXT,
                        error TEXT,
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        first_failed_at TEXT,
                        last_attempt_at TEXT,
                        error_type TEXT,
                        failure_category TEXT,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (archive_id, stage, item_key)
                    );
                    CREATE INDEX IF NOT EXISTS checkpoint_archive.checkpoint_archive_stage_order
                        ON checkpoint_archive_items(archive_id, stage, ordinal, item_key);
                    """
                )
                archive_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA checkpoint_archive.table_info(checkpoint_archive_items)"
                    )
                }
                for name, definition in {
                    "attempt_count": "INTEGER NOT NULL DEFAULT 0",
                    "first_failed_at": "TEXT",
                    "last_attempt_at": "TEXT",
                    "error_type": "TEXT",
                    "failure_category": "TEXT",
                }.items():
                    if name not in archive_columns:
                        connection.execute(
                            "ALTER TABLE checkpoint_archive.checkpoint_archive_items "
                            f"ADD COLUMN {name} {definition}"
                        )
                if connection.execute(
                    "SELECT 1 FROM checkpoint_archive.checkpoint_archive_meta "
                    "WHERE archive_id = ?",
                    (normalized_archive_id,),
                ).fetchone() is not None:
                    raise ValueError(
                        f"archive_id already exists: {normalized_archive_id!r}"
                    )

                if item_keys is None:
                    selection_sql = "stage = ?"
                else:
                    selection_sql = (
                        "stage = ? AND item_key IN "
                        "(SELECT item_key FROM selected_archive_keys)"
                    )
                if normalized_stage == "metadata_conversion":
                    blocks.create_tables(connection, schema="checkpoint_archive")
                    for (attempt,) in connection.execute(
                        f"SELECT DISTINCT json_extract(payload, '$.attempt') FROM checkpoint_items WHERE {selection_sql} "
                        "AND json_extract(payload,'$._storage')=?", (normalized_stage, blocks.FORMAT)
                    ):
                        for table in ("checkpoint_blocks", "checkpoint_streams"):
                            connection.execute(f"INSERT OR IGNORE INTO checkpoint_archive.{table} "
                                               f"SELECT * FROM main.{table} WHERE attempt=?", (attempt,))
                source_count = int(connection.execute(
                    f"SELECT COUNT(*) FROM checkpoint_items WHERE {selection_sql}",
                    (normalized_stage,),
                ).fetchone()[0])
                if item_keys is not None and source_count != len(item_keys):
                    missing_count = len(item_keys) - source_count
                    raise ValueError(
                        f"{missing_count} selected checkpoint item(s) were not present "
                        f"in stage {normalized_stage!r}"
                    )
                connection.execute(
                    """
                    INSERT INTO checkpoint_archive.checkpoint_archive_meta(
                        archive_id, source_path, stage, item_count, metadata
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        normalized_archive_id,
                        str(self.path),
                        normalized_stage,
                        source_count,
                        metadata_json,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO checkpoint_archive.checkpoint_archive_items(
                        archive_id, stage, item_key, ordinal, status, payload,
                        error, attempt_count, first_failed_at, last_attempt_at,
                        error_type, failure_category, updated_at
                    )
                    SELECT ?, stage, item_key, ordinal, status, payload, error,
                           attempt_count, first_failed_at, last_attempt_at,
                           error_type, failure_category, updated_at
                    FROM checkpoint_items WHERE """ + selection_sql,
                    (normalized_archive_id, normalized_stage),
                )
                archived_count = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM "
                        "checkpoint_archive.checkpoint_archive_items "
                        "WHERE archive_id = ? AND stage = ?",
                        (normalized_archive_id, normalized_stage),
                    ).fetchone()[0]
                )
                if archived_count != source_count:
                    raise RuntimeError(
                        "checkpoint archive count did not match the live stage"
                    )
                connection.execute(
                    f"DELETE FROM checkpoint_items WHERE {selection_sql}",
                    (normalized_stage,),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                if attached:
                    connection.execute("DETACH DATABASE checkpoint_archive")
                connection.close()

        return {
            "archive_id": normalized_archive_id,
            "stage": normalized_stage,
            "item_count": source_count,
            "archive_path": str(destination),
        }

    def wait_for_provider_slot(
        self,
        provider: str,
        *,
        min_interval_seconds: int | float,
    ) -> float:
        """Pace one provider across every process sharing this run store."""
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider must be a non-empty string")
        if (
            isinstance(min_interval_seconds, bool)
            or not isinstance(min_interval_seconds, (int, float))
            or min_interval_seconds < 0
        ):
            raise ValueError("provider interval must be a non-negative number")
        interval = float(min_interval_seconds)
        lock_directory = self.path.with_name(f"{self.path.name}.locks")
        lock_directory.mkdir(parents=True, exist_ok=True)
        provider_hash = hashlib.sha256(
            provider.strip().lower().encode("utf-8")
        ).hexdigest()
        pace_path = lock_directory / f"provider-{provider_hash}.pace"

        with open(pace_path, "a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                handle.seek(0)
                try:
                    next_allowed = float(handle.read().decode("ascii") or "0")
                except (UnicodeDecodeError, ValueError):
                    next_allowed = 0.0
                now = time.time()
                next_allowed = min(next_allowed, now + interval)
                delay = max(0.0, next_allowed - now)
                if delay:
                    time.sleep(delay)
                granted_at = time.time()
                handle.seek(0)
                handle.truncate()
                handle.write(f"{granted_at + interval:.9f}".encode("ascii"))
                handle.flush()
                os.fsync(handle.fileno())
                return delay
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def item_lock(
        self,
        stage: str,
        key: str,
        *,
        timeout_seconds: int | float | None = None,
    ):
        """Serialize expensive work for one checkpoint item across processes."""
        timeout_seconds = self._validated_lock_timeout(
            self.default_item_lock_timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        lock_directory = self.path.with_name(f"{self.path.name}.locks")
        lock_directory.mkdir(parents=True, exist_ok=True)
        lock_name = hashlib.sha256(f"{stage}\0{key}".encode("utf-8")).hexdigest()
        lock_path = lock_directory / f"{lock_name}.lock"
        with open(lock_path, "a+b") as handle:
            if timeout_seconds is None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            else:
                deadline = time.monotonic() + float(timeout_seconds)
                while True:
                    try:
                        fcntl.flock(
                            handle.fileno(),
                            fcntl.LOCK_EX | fcntl.LOCK_NB,
                        )
                        break
                    except BlockingIOError as error:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise CheckpointItemLockTimeout(
                                f"checkpoint item lock timed out: {stage}:{key}"
                            ) from error
                        time.sleep(min(0.05, remaining))
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def item_locks(
        self,
        stage: str,
        keys,
        *,
        timeout_seconds: int | float | None = None,
    ):
        """Acquire multiple item locks in deterministic order."""

        with ExitStack() as stack:
            for key in sorted({str(value) for value in keys}):
                stack.enter_context(
                    self.item_lock(
                        stage,
                        key,
                        timeout_seconds=timeout_seconds,
                    )
                )
            yield

    @staticmethod
    def _item(row, connection, *, summary=False, report=False) -> dict:
        raw = row["payload"]
        payload = json.loads(raw) if raw is not None else None
        item = {
            "stage": row["stage"],
            "key": row["item_key"],
            "ordinal": row["ordinal"],
            "status": row["status"],
            "payload": payload,
            "error": row["error"],
            "attempt_count": row["attempt_count"],
            "first_failed_at": row["first_failed_at"],
            "last_attempt_at": row["last_attempt_at"],
            "error_type": row["error_type"],
            "failure_category": row["failure_category"],
        }
        return CheckpointStore.decode_metadata_item(item, connection, raw, summary=summary, report=report)

    @staticmethod
    def decode_metadata_item(item, connection, raw, *, summary=False, report=False):
        payload = item["payload"]
        if item["stage"] != "metadata_conversion" or not isinstance(payload, dict):
            return item
        if blocks.is_marker(payload):
            attempt = payload["attempt"]
            item["storage_attempt"] = attempt
            if payload.get('ena_origin'):
                item['ena_origin'] = payload['ena_origin']
            for name in payload.get("external_columns", []):
                if item.get(name) == f"checkpoint:{attempt}/{name}" and (report or not summary):
                    item[name] = blocks.read_json(connection, attempt, name)
            if not summary:
                item["payload"] = blocks.read_conversion(connection, attempt)
                return item
            item.update(package_count=payload["package_count"], has_provider_retry=payload["has_provider_retry"],
                        retry_at=payload["retry_at"])
            if item.get('ena_origin'):
                from .ena_repairs import due_at
                due = due_at(connection,item['ena_origin'])
                if due is None:
                    item.pop('ena_origin')
                    item['has_provider_retry'] = payload.get('other_provider_retry',False)
                else:
                    item['retry_at'] = due
            item["payload"] = {"input_hash": payload["input_hash"], "outcome": {"completeness": payload["completeness"]}}
            if report and payload["has_provider_retry"]:
                item["provider_issues"] = blocks.read_json(connection, attempt, "issues")
        elif summary:
            issues = retryable_provider_issues(item)
            item.update(package_count=len(payload.get("packages") or ()), has_provider_retry=bool(issues),
                        retry_at=retry_at(item), legacy_version=payload.get("attempt_id") or
                        hashlib.sha256(raw.encode()).hexdigest())
            if report:
                item["provider_issues"] = issues
            item["payload"] = {"input_hash": payload.get("input_hash"),
                               "outcome": {"completeness": (payload.get("outcome") or {}).get("completeness")}}
        return item


def is_retryable_error(error: Exception) -> bool:
    try:
        from agentic_curator.curators.structured_response import (
            InvalidModelOutputError,
        )
    except ImportError:
        InvalidModelOutputError = ()  # type: ignore[assignment]
    if InvalidModelOutputError and isinstance(error, InvalidModelOutputError):
        return False
    if isinstance(
        error,
        (
            HostRequestCooldownDeferred,
            TimeoutError,
            ConnectionError,
            IncompleteRead,
            ProtocolError,
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
        ),
    ):
        return True
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    if status in {403, 408, 425, 429} or (
        isinstance(status, int) and status >= 500
    ):
        return True
    trace = getattr(error, "request_trace", None)
    return bool(
        trace
        and trace.get("status") in {"failed", "deferred"}
        and any(
            item.get("retry_category") == "retryable"
            for item in trace.get("errors", [])
            if isinstance(item, dict)
        )
    )


def failure_category(error: Exception) -> str:
    try:
        from agentic_curator.curators.structured_response import (
            InvalidModelOutputError,
        )
    except ImportError:
        InvalidModelOutputError = ()  # type: ignore[assignment]
    if InvalidModelOutputError and isinstance(error, InvalidModelOutputError):
        return "invalid_output"
    if is_retryable_error(error):
        return "transient"
    return "permanent"
