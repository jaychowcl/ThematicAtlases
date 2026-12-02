"""Durable provider-call accounting for one trace. Limits are opt-in."""
from contextlib import contextmanager
import hashlib
import json
import os

from agentic_curator.llm.generation import generation_recorder, operation_context


class ReviewRepairExhausted(RuntimeError):
    """The paper already consumed its one structured correction."""


class ReviewLimit(RuntimeError):
    """The next model call would exceed a configured review stop condition."""


def _setting(name):
    value = os.getenv(name)
    if value is None:
        return None
    if not value.isdigit() or int(value) < 1:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


class ReviewUsage:
    def __init__(self, store):
        self.store = store
        self.tokens = _setting("TA_REVIEW_TOKEN_LIMIT")
        self.failures = _setting("TA_REVIEW_FAILURE_LIMIT")
        from .settled_review import settings
        self.trial = settings(store)
        if self.trial:
            self.tokens, self.failures = self.trial["tokens"], self.trial["failures"]
        with store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS review_model_calls(
                call_id TEXT UNIQUE NOT NULL, publication_id TEXT, operation TEXT, model TEXT, provider TEXT,
                started_at TEXT DEFAULT CURRENT_TIMESTAMP, state TEXT, provider_call_id TEXT, model_version TEXT,
                input_tokens INTEGER, output_tokens INTEGER, thinking_tokens INTEGER, cached_tokens INTEGER,
                total_tokens INTEGER, validation TEXT, attempt INTEGER, error_type TEXT)""")
            existing = {row[1] for row in db.execute("PRAGMA table_info(review_model_calls)")}
            for name in ("finish_reason", "validation_reason", "reason_code"):
                if name not in existing:
                    db.execute(f"ALTER TABLE review_model_calls ADD COLUMN {name} TEXT")
            if self.trial:
                for name, sql_type in (("reservation","INTEGER"), ("request_hash","TEXT"), ("response_json","TEXT"),
                                       ("evidence_hash","TEXT"), ("chunk_hash","TEXT")):
                    if name not in existing:
                        db.execute(f"ALTER TABLE review_model_calls ADD COLUMN {name} {sql_type}")
                db.execute("CREATE INDEX IF NOT EXISTS review_call_request ON review_model_calls(publication_id,evidence_hash,request_hash)")

    def check_failures(self):
        if self.failures is None:
            return
        with self.store._connection() as db:
            self._check_failures(db)

    def _check_failures(self, db):
        if self.failures is None:
            return
        recent = db.execute("""SELECT validation FROM review_model_calls WHERE validation IS NOT NULL
                               ORDER BY rowid DESC LIMIT ?""", (self.failures,)).fetchall()
        if len(recent) == self.failures and all(row[0] == "invalid" for row in recent):
            raise ReviewLimit(f"Review reached {self.failures} consecutive invalid generations")

    def event(self, event, fields):
        call = fields["call_id"]
        if self.trial and event == "preflight_failed":
            raise ReviewLimit(f"Token reservation unavailable ({fields.get('error_type')})")
        held = None
        with self.store._connection() as db:
            if self.trial and event == "lookup":
                from .review_trial import Trial
                Trial.check_open(db)
                row = db.execute("""SELECT response_json FROM review_model_calls WHERE publication_id=?
                    AND evidence_hash=? AND request_hash=? AND attempt=? AND state='received' AND total_tokens IS NOT NULL
                    ORDER BY rowid DESC LIMIT 1""", (fields["publication_id"], fields["evidence_hash"],
                    fields["request_hash"],fields.get("attempt",1))).fetchone()
                if row and row[0]:
                    return json.loads(row[0])
                if db.execute("SELECT 1 FROM review_model_calls WHERE total_tokens IS NULL LIMIT 1").fetchone():
                    raise ReviewLimit("Review has an unaccounted generation")
                self._check_failures(db)
                return None
            if event == "started":
                db.execute("BEGIN IMMEDIATE")
                if self.tokens is not None:
                    total, unknown = db.execute("""SELECT coalesce(sum(total_tokens),0),
                        count(*) FILTER (WHERE state IN ('started','received') AND total_tokens IS NULL)
                        FROM review_model_calls""").fetchone()
                    if total >= self.tokens or unknown:
                        raise ReviewLimit(f"Review token limit {self.tokens}: {total} reported, {unknown} unaccounted calls")
                if self.trial:
                    from .review_trial import Trial
                    Trial.check_open(db)
                    reservation = fields.get("token_reservation")
                    reported, unknown = db.execute("""SELECT coalesce(sum(total_tokens),0),
                        count(*) FILTER(WHERE total_tokens IS NULL) FROM review_model_calls""").fetchone()
                    if unknown or not isinstance(reservation,int) or reservation <= 0 or reported + reservation > self.tokens:
                        raise ReviewLimit(f"Trial tokens: {reported} reported, {reservation} requested, {unknown} unaccounted")
                    if fields.get("attempt",1) > 1 and db.execute("""SELECT 1 FROM review_model_calls
                            WHERE publication_id=? AND attempt>1 LIMIT 1""",(fields["publication_id"],)).fetchone():
                        raise ReviewRepairExhausted("Paper correction limit reached")
                self._check_failures(db)
                db.execute("""INSERT INTO review_model_calls(call_id,publication_id,operation,model,provider,attempt,state)
                              VALUES(?,?,?,?,?,?,'started')""", (call, fields.get("publication_id"),
                           fields.get("operation"), fields.get("model"), fields.get("provider"), fields.get("attempt")))
                if self.trial:
                    db.execute("""UPDATE review_model_calls SET reservation=?,request_hash=?,evidence_hash=?,chunk_hash=?
                        WHERE call_id=?""", (reservation,fields.get("request_hash"),fields.get("evidence_hash"),
                                            fields.get("chunk_hash"),call))
            elif event == "received":
                usage = fields.get("usage") or {}
                db.execute("""UPDATE review_model_calls SET state='received',provider_call_id=?,model_version=?,
                       input_tokens=?,output_tokens=?,thinking_tokens=?,cached_tokens=?,total_tokens=?,finish_reason=coalesce(?,finish_reason) WHERE call_id=?""",
                       (fields.get("provider_call_id"),fields.get("model_version"),
                        *(usage.get(k) for k in ("input_tokens","output_tokens","thinking_tokens","cached_tokens","total_tokens")),fields.get("finish_reason"),call))
                if self.trial:
                    total = usage.get("total_tokens")
                    reserved = db.execute("SELECT reservation FROM review_model_calls WHERE call_id=?", (call,)).fetchone()
                    if not isinstance(total,int) or total < 0 or not reserved or total > reserved[0]:
                        held = "Model usage is missing or exceeds its reservation"
                if self.trial and fields.get("response"):
                    db.execute("UPDATE review_model_calls SET response_json=? WHERE call_id=?",
                               (json.dumps({k:v for k,v in fields["response"].items() if k != "raw_response"},default=str),call))
            elif event == "validated":
                db.execute("""UPDATE review_model_calls SET validation=?,attempt=?,finish_reason=coalesce(?,finish_reason),
                              validation_reason=?,reason_code=? WHERE call_id=?""",
                           (fields["validation"],fields["attempt"],fields.get("finish_reason"),
                            fields.get("validation_reason"),fields.get("reason_code"),call))
            elif event == "failed":
                db.execute("UPDATE review_model_calls SET state='failed',reason_code='transport_failure',error_type=? WHERE call_id=?",
                           (fields.get("error_type"),call))


        if held:
            raise ReviewLimit(held)


def reported_usage(store):
    """Include provider receipts in the final summary, preserving unreported counters as null."""
    if not hasattr(store, '_connection'):
        return {}
    with store._connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='review_model_calls'").fetchone():
            return {}
        calls = [{k:r[k] for k in r.keys() if k != "response_json"} for r in db.execute(
            "SELECT * FROM review_model_calls ORDER BY rowid")]
    fields = ('input_tokens','output_tokens','thinking_tokens','cached_tokens','total_tokens')
    totals = {}
    for name in fields:
        observed = [call[name] for call in calls if call[name] is not None]
        totals[name] = sum(observed) if observed else None
    return {'review_model_usage':{'calls':calls, 'observed_totals':totals,
            'calls_without_reported_total':sum(c['total_tokens'] is None for c in calls)}}


@contextmanager
def account_review(store, publication_id, proof=None):
    if not hasattr(store, "_connection"):
        yield
        return
    ledger = ReviewUsage(store)
    def record(event, fields):
        if proof and event in {"lookup", "started"}:
            proof.check()
        return ledger.event(event, fields)
    with generation_recorder(record), operation_context(run_id=store.path.parent.name,
            stage="thematic_review", publication_id=publication_id, bounded_review=bool(proof),
            evidence_hash=proof.identity if proof else None):
        yield


def apply_review_retry(store, key, checkpoint):
    """Under the paper lock, reopen a specifically selected failure once in final review."""
    if not checkpoint or checkpoint.get("status") != "terminal_error" or not hasattr(store, "get_meta"):
        return False
    target = store.get_meta("review_repair/" + key)
    if not target or checkpoint["attempt_count"] != target["attempt_count"]:
        return False
    position = store.get_meta("pipeline_position") or {}
    if position.get("stage") != "review" or position.get("early_review"):
        return False
    if receipt_hash(checkpoint["payload"]) != target["sha256"]:
        return False
    if hasattr(store, "_connection") and os.getenv("TA_REVIEW_FAILURE_LIMIT"):
        ReviewUsage(store).check_failures()
    store.request_retries(items={"thematic_review":[key]})
    return True

def receipt_hash(payload):
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def attested_decision(store, key, checkpoint, input_hash, text_ref, identity):
    """Reuse an offline revalidated result only for this exact source and target."""
    if not checkpoint or checkpoint.get("status") != "available" or not hasattr(store, "get_meta"):
        return None
    payload = checkpoint["payload"]
    if payload.get("text_ref") != text_ref or payload.get("input_hash") == input_hash:
        return None
    selector = store.get_meta("review_reuse/" + key)
    if not selector or selector["target_input_hash"] != input_hash or selector["prior_sha256"] != receipt_hash(payload):
        return None
    position = store.get_meta("pipeline_position") or {}
    if position.get("stage") != "review" or position.get("early_review") or payload["review"].get("review_status") != "completed":
        return None
    return {**payload["review"], "review_input_hash":input_hash, "reviewer_identity":identity,
            "revalidated_from":{"input_hash":payload["input_hash"],"reviewer_identity":payload["reviewer_identity"],
                                "receipt_sha256":selector["prior_sha256"]}}
