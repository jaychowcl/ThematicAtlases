"""Durable, trace-local limits and resumable chunk receipts for a supervised trial."""
from dataclasses import replace
import json

from .review_usage import ReviewLimit
from .settled_review import StaleEvidence, settings


class Trial:
    def __init__(self, store):
        self.store = store
        self.config = settings(store)
        if not self.config:
            raise ValueError("No sealed review trial")
        with store._connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS review_trial_papers(ref TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS review_trial_chunks(
                ref TEXT, input_hash TEXT, chunk_hash TEXT, result TEXT, PRIMARY KEY(ref,input_hash,chunk_hash))""")

            db.execute("""CREATE TABLE IF NOT EXISTS review_trial_final_retries(
                ref TEXT PRIMARY KEY, input_hash TEXT NOT NULL)""")

    def claim(self, ref, final_hash=None):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_open(db)
            if final_hash is not None:
                row = db.execute("SELECT input_hash FROM review_trial_final_retries WHERE ref=?", (ref,)).fetchone()
                if row and row[0] != final_hash:
                    raise StaleEvidence("Designated final retry has already been claimed")
                db.execute("INSERT OR IGNORE INTO review_trial_final_retries VALUES(?,?)", (ref,final_hash))
            if db.execute("SELECT 1 FROM review_trial_papers WHERE ref=?", (ref,)).fetchone():
                return
            if db.execute("SELECT count(*) FROM review_trial_papers").fetchone()[0] >= self.config["papers"]:
                raise ReviewLimit("Trial paper limit reached")
            db.execute("INSERT INTO review_trial_papers VALUES(?, 'claimed')", (ref,))

    @staticmethod
    def check_open(db):
        row = db.execute("SELECT value FROM checkpoint_meta WHERE key='fibrosis_review_pause'").fetchone()
        if row:
            raise ReviewLimit(json.loads(row[0])["reason"])

    def pause(self, reason):
        with self.store._connection() as db:
            db.execute("INSERT OR IGNORE INTO checkpoint_meta(key,value) VALUES('fibrosis_review_pause',?)",
                       (self.store._json({"reason":str(reason)}),))
        self.store.set_meta("pipeline_position", {"early_review":False, "early_review_state":"paused",
                                                 "early_review_reason":str(reason)})

    def finish(self, ref, state):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE review_trial_papers SET state=? WHERE ref=?", (state,ref))
            count = db.execute("SELECT count(*) FROM review_trial_papers WHERE state!='claimed'").fetchone()[0]
        if count >= self.config["papers"]:
            self.pause("Trial paper limit reached")

    def chunks(self, proof, input_hash):
        return ChunkReceipts(self, proof, input_hash)


class ChunkReceipts:
    def __init__(self, trial, proof, input_hash):
        self.trial, self.proof, self.input_hash = trial, proof, input_hash

    def complete(self, review):
        from agentic_curator.curators.thematic_reviewer.full_evidence import VERSION
        coverage = (review.get("raw_review") or {}).get("evidence_coverage") or {}
        chunks = coverage.get("chunks") or []
        if (coverage.get("version") != VERSION or coverage.get("complete") is not True or not chunks
                or any(not isinstance(row.get("sources"), int) or row["sources"] < 1 for row in chunks)
                or sum(row["sources"] for row in chunks) != coverage.get("source_count")):
            return False
        if len(chunks) == 1:
            return bool(chunks[0].get("sha256"))
        with self.trial.store._connection() as db:
            received = {key:len(json.loads(result)) for key,result in db.execute(
                "SELECT chunk_hash,result FROM review_trial_chunks WHERE ref=? AND input_hash=?",
                (self.proof.ref,self.input_hash))}
        return all(row.get("sha256") in received and received[row["sha256"]] == row.get("findings") for row in chunks)

    def get(self, chunk_hash):
        self.proof.check()
        with self.trial.store._connection() as db:
            row = db.execute("SELECT result FROM review_trial_chunks WHERE ref=? AND input_hash=? AND chunk_hash=?",
                             (self.proof.ref,self.input_hash,chunk_hash)).fetchone()
            return json.loads(row[0]) if row else None

    def put(self, chunk_hash, result):
        with self.proof.transaction() as db:
            db.execute("INSERT OR IGNORE INTO review_trial_chunks VALUES(?,?,?,?)",
                       (self.proof.ref,self.input_hash,chunk_hash,self.trial.store._json(result)))

    def article(self, primary):
        from .evidence import text_hash
        parts, seen = [primary], {text_hash(primary)}
        for key, expected, *_ in self.proof.inputs["text_routes"]:
            current = self.trial.store.get("publication_text", key)
            text = ((current or {}).get("payload") or {}).get("publication", {}).get("text")
            if text_hash(text) != expected:
                raise StaleEvidence("Publication text changed")
            if expected not in seen:
                parts.append(text)
                seen.add(expected)
        return "\n\n".join(parts)

    def packages(self):
        from .conversion_records import projected_payload
        for key, attempt in sorted(self.proof.inputs["attempts"].items()):
            item = self.trial.store.get("metadata_conversion",key,summary=True)
            if not item or (item.get("storage_attempt") or item.get("legacy_version")) != attempt:
                raise StaleEvidence("Study attempt changed")
            source, _, headers = projected_payload(self.trial.store,item)
            for index in range(len(headers)):
                yield key.split(":",1)[1], replace(source,index=index).package()
