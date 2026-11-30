"""Read-only admission of workflow traces before any writable SQLite open."""
from contextlib import closing
import hashlib
import json
import sqlite3
from pathlib import Path

WORKFLOW_CHECKPOINT_CONTRACT = "2.1"
READABLE_CHECKPOINT_CONTRACTS = ("2.0", WORKFLOW_CHECKPOINT_CONTRACT)
REVIEW_SNAPSHOT_FORMAT = 1


def validate_trace(directory, *, required=True):
    manifest_path = Path(directory) / "00_run_manifest.json"
    if not manifest_path.exists() and not required:
        return {}
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict) or manifest.get("workflow_checkpoint_contract") not in READABLE_CHECKPOINT_CONTRACTS:
        raise ValueError("trace requires checkpoint migration to workflow contract 2.1; existing files were not changed")
    return manifest

def prepare_block_format(directory):
    """Fence v2.0 writers before the first v2.1 block or roster can be published."""
    directory = Path(directory).resolve()
    if validate_trace(directory, required=False).get("workflow_checkpoint_contract") != "2.0":
        return
    from .archive import workflow_activity_lock
    from .trace import atomic_text_output
    path = directory / "00_run_manifest.json"
    with workflow_activity_lock(directory.parent, exclusive=True):
        manifest = validate_trace(directory)
        if manifest["workflow_checkpoint_contract"] != "2.0":
            return
        database = directory / "atlas_run.sqlite3"
        if database.exists():
            with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run'").fetchone():
                    row = db.execute("SELECT config_json,config_sha256 FROM run WHERE run_id=?",
                                     (directory.name,)).fetchone()
                    if row:
                        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
                            raise ValueError("Cannot upgrade trace with an invalid configuration checksum")
                        config = json.loads(row[0])
                        config["workflow_checkpoint_contract"] = WORKFLOW_CHECKPOINT_CONTRACT
                        encoded = json.dumps(config, sort_keys=True, separators=(",", ":"))
                        db.execute("UPDATE run SET config_json=?,config_sha256=? WHERE run_id=?",
                                   (encoded, hashlib.sha256(encoded.encode()).hexdigest(), directory.name))
        # If interrupted after the ledger commit, repeating this update is idempotent.
        manifest["workflow_checkpoint_contract"] = WORKFLOW_CHECKPOINT_CONTRACT
        with atomic_text_output(path) as handle:
            json.dump(manifest, handle, indent=2)
