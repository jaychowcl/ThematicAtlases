"""PublicationReviewStage: a typed operation shared by caller-specific scheduling."""
from __future__ import annotations
from dataclasses import dataclass
from agentic_curator.llm.generation import operation_context
from ThematicAtlases.runtime.review_usage import account_review, apply_review_retry, attested_decision, ReviewLimit, ReviewUsage
from typing import Any, TYPE_CHECKING
from .results import ReviewResult
if TYPE_CHECKING:
    from ThematicAtlases.filterer.review import PublicationTextReviewer
import inspect
import json
from ThematicAtlases.checkpoint import failure_category, is_retryable_error
from ThematicAtlases.runtime_contracts import safe_error_json, safe_error_mapping
import logging
logger = logging.getLogger("ThematicAtlases.filterer.review")


@dataclass(frozen=True, kw_only=True)
class PublicationReviewRequest:
    publication_ref: str
    publication_text: dict
    context: dict
    theme: str
    reviewer: Any
    checkpoint_store: Any
    index: int
    input_hash: str
    identity_hash: str
    strategy: str
    reviewer_identity: dict
    criteria: list[dict[str, str]] | None
    review_filter: str = "none"


class PublicationReviewStage:
    def __init__(self, owner: PublicationTextReviewer):
        self.owner = owner

    def run(self, request: PublicationReviewRequest) -> ReviewResult:
        from ThematicAtlases.runtime.settled_review import StaleEvidence
        try:
            return self._run_current(request)
        except StaleEvidence:
            logger.info("Collection evidence changed for %s", request.publication_ref)
            text = {k:v for k,v in request.publication_text.items() if k != "agentic_curator"}
            return ReviewResult(publication_text=text, reviewed=0, reused=0, failed=0)

    def _run_current(self, request):
        return ReviewResult(**self._execute(
            publication_ref=request.publication_ref,
            publication_text=request.publication_text,
            context=request.context,
            theme=request.theme,
            reviewer=request.reviewer,
            checkpoint_store=request.checkpoint_store,
            index=request.index,
            input_hash=request.input_hash,
            identity_hash=request.identity_hash,
            strategy=request.strategy,
            reviewer_identity=request.reviewer_identity,
            criteria=request.criteria,
        ))

    def _execute(
        self,
        *,
        publication_ref: str,
        publication_text: dict,
        context: dict,
        theme: str,
        reviewer,
        checkpoint_store,
        index: int,
        input_hash: str,
        identity_hash: str,
        strategy: str,
        reviewer_identity: dict,
        criteria: list[dict[str, str]] | None,
    ) -> dict:
        stage_owner = self.owner
        from ThematicAtlases.filterer.review import AGENTIC_CURATOR, REVIEW_CONTRACT_VERSION
        from ThematicAtlases.runtime.evidence import reference_text
        from ThematicAtlases.runtime import settled_review
        from ThematicAtlases.runtime.review_trial import Trial
        from agentic_curator.curators.thematic_reviewer.full_evidence import IncompleteEvidence
        from ThematicAtlases.runtime.review_usage import ReviewRepairExhausted
        proof = trial = None
        if settled_review.settings(checkpoint_store):
            proof = settled_review.inspect_paper(checkpoint_store, publication_ref, context.get("collected_study_attempts", {}))
            if not proof.ready or proof.identity != context.get("collected_evidence_sha256"):
                raise settled_review.StaleEvidence("Review requires the current settled evidence")
            if settled_review.final_only(checkpoint_store, stage_owner._review_checkpoint_key(strategy, publication_ref)):
                raise settled_review.StaleEvidence("Selected historical retry belongs to final review")
            trial = Trial(checkpoint_store)
            publication_text = proof.text
        text_ref = reference_text(checkpoint_store, publication_ref, publication_text) if checkpoint_store is not None else None
        checkpoint_key = stage_owner._review_checkpoint_key(strategy, publication_ref)
        checkpoint = (
            checkpoint_store.get("thematic_review", checkpoint_key)
            if checkpoint_store is not None
            else None
        )
        if apply_review_retry(checkpoint_store, checkpoint_key, checkpoint):
            checkpoint = checkpoint_store.get("thematic_review", checkpoint_key)
        payload = (checkpoint or {}).get("payload") or {}
        saved_review = (
            (checkpoint or {}).get("status") in {"available", "terminal_error"}
            and payload.get("input_hash") == input_hash
            and payload.get("text_ref") == text_ref
            and isinstance(payload.get("review"), dict)
        )
        attested = attested_decision(checkpoint_store, checkpoint_key, checkpoint, input_hash, text_ref, reviewer_identity)
        if attested and not proof:
            publication_text = {**publication_text, AGENTIC_CURATOR:attested}
        if saved_review and proof:
            saved_review = (payload.get("evidence_snapshot") == proof.inputs and
                            (checkpoint["status"] != "available" or trial.chunks(proof,input_hash).complete(payload["review"])))
        if saved_review:
            publication_text = {**publication_text, AGENTIC_CURATOR: payload["review"]}

        def save(stage, key, ordinal, status, payload, **errors):
            if proof:
                proof.save(key, ordinal, status, payload, **errors)
            else:
                checkpoint_store.put(stage, key, ordinal, status, payload=payload, **errors)

        def review_payload(review):
            return {
                **({"evidence_snapshot":proof.inputs} if proof else {}),
                "text_ref": text_ref, "review": review, "input_hash": input_hash,
                "identity_hash": identity_hash, "review_contract_version": REVIEW_CONTRACT_VERSION,
                "strategy": strategy, "publication_ref": publication_ref,
                "reviewer_identity": reviewer_identity,
            }

        existing_review = publication_text.get(AGENTIC_CURATOR)
        coverage_context = stage_owner._metadata_context(context)
        if (
            isinstance(existing_review, dict)
            and existing_review.get("theme") == theme
            and existing_review.get("strategy") == strategy
            and existing_review.get("review_input_hash") == input_hash
            and not (
                (checkpoint or {}).get("status") == "retryable_error"
                and payload.get("input_hash") == input_hash and payload.get("text_ref") == text_ref
            )
        ):
            if proof:
                proof.check()
            if checkpoint_store is not None and not saved_review:
                status = "available" if existing_review.get("review_status") == "completed" else "terminal_error"
                error = existing_review.get("error")
                error_fields = {}
                if status == "terminal_error" and isinstance(error, dict) and error.get("contract_version") == "1.0":
                    from meta_standards_converter.runtime_contracts import SafeErrorEnvelope
                    envelope = SafeErrorEnvelope.from_dict(error)
                    retryable = envelope.retry_category.value == "retryable"
                    status = "retryable_error" if retryable else "terminal_error"
                    error_fields = dict(error=json.dumps(envelope.to_dict()), error_type=envelope.error_type,
                                        failure_category="transient" if retryable else "permanent")
                save("thematic_review", checkpoint_key, index, status,
                                     payload=review_payload(existing_review), **error_fields)
            if trial:
                trial.finish(publication_ref, "completed" if existing_review.get("review_status") == "completed" else "failed")
            return {
                "publication_text": publication_text,
                "reviewed": 0,
                "reused": 1,
                "failed": 0,
            }

        try:
            review_options = {
                "publication_text": publication_text.get("text", ""),
                "theme": theme,
                "metadata": context.get("metadata"),
                "title": context.get("title"),
                "accessions": context.get("accessions", []),
                "strategy": strategy,
            }
            if criteria is not None:
                review_options["criteria"] = criteria
            signature = inspect.signature(reviewer.review_relevancy)
            accepts_kwargs = any(
                parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            )
            if not accepts_kwargs:
                review_options = {
                    key: value
                    for key, value in review_options.items()
                    if key in signature.parameters
                }
            with account_review(checkpoint_store, publication_ref, proof), operation_context(accessions=context.get('accessions', [])):
                if trial:
                    from agentic_curator.curators.thematic_reviewer import full_evidence
                    protected = checkpoint_store.get_meta("review_repair/" + checkpoint_key)
                    trial.claim(publication_ref, final_hash=input_hash if protected else None)
                    review_options.setdefault("criteria", None)
                    review = full_evidence.review(reviewer, trial.chunks(proof, input_hash), **review_options)
                else:
                    review = reviewer.review_relevancy(**review_options)
        except ReviewLimit as error:
            if trial:
                trial.pause(str(error))
            raise
        except settled_review.StaleEvidence:
            raise
        except (IncompleteEvidence, ReviewRepairExhausted) as error:
            if not trial:
                raise
            settled_review.record_admission(checkpoint_store, [(publication_ref, str(error))])
            trial.finish(publication_ref, "unreviewed")
            ReviewUsage(checkpoint_store).check_failures()
            return {"publication_text":publication_text, "reviewed":0, "reused":0, "failed":0}
        except Exception as error:
            from agentic_curator.llm.structured_response import InvalidModelOutputError
            if trial and not isinstance(error, InvalidModelOutputError):
                reason = f"Review held on {type(error).__name__} for {publication_ref}"
                trial.pause(reason)
                logger.exception("Trial worker stopped while processing %s", publication_ref)
                raise ReviewLimit(reason) from error
            logger.error(
                "Atlas thematic review failed publication_ref=%s error_type=%s; retaining publication as unreviewed",
                publication_ref,
                type(error).__name__,
            )
            safe_error = safe_error_mapping(
                error,
                provider="agentic_curator",
                stage="thematic_review",
                item_id=publication_ref,
                retryable=is_retryable_error(error),
            )
            failed_review = {
                "theme": theme,
                "strategy": strategy,
                "review_status": "failed",
                "error_type": type(error).__name__,
                "error": safe_error,
                "attempts": getattr(error, "attempts", []),
                "review_input_hash": input_hash,
                "review_contract_version": REVIEW_CONTRACT_VERSION,
                "reviewer_identity": reviewer_identity,
            }
            if coverage_context is not None:
                failed_review["metadata_context"] = coverage_context
            publication_text[AGENTIC_CURATOR] = failed_review
            if checkpoint_store is not None:
                save(
                    "thematic_review",
                    checkpoint_key,
                    index,
                    "retryable_error"
                    if is_retryable_error(error)
                    else "terminal_error",
                    payload={
                        **review_payload(publication_text[AGENTIC_CURATOR]),
                        **(
                            {"next_retry_at": float(error.retry_at)}
                            if getattr(error, "retry_at", None) is not None
                            else {}
                        ),
                    },
                    error=safe_error_json(
                        error,
                        provider="agentic_curator",
                        stage="thematic_review",
                        item_id=publication_ref,
                        retryable=is_retryable_error(error),
                    ),
                    error_type=type(error).__name__,
                    failure_category=failure_category(error),
                )
            if trial:
                trial.finish(publication_ref, "failed")
            if hasattr(checkpoint_store, "_connection"):
                ReviewUsage(checkpoint_store).check_failures()
            return {
                "publication_text": publication_text,
                "reviewed": 0,
                "reused": 0,
                "failed": 1,
            }

        publication_text[AGENTIC_CURATOR] = stage_owner.agentic_curator_review(
            theme=theme,
            review=review,
            strategy=strategy,
            review_input_hash=input_hash,
            metadata_context=coverage_context,
            reviewer_identity=reviewer_identity,
        )
        accepted = publication_text[AGENTIC_CURATOR].get('review_status') == 'completed'
        if not accepted:
            logger.warning('Atlas thematic review returned an unresolved outcome publication_ref=%s', publication_ref)
        if checkpoint_store is not None:
            save(
                "thematic_review",
                checkpoint_key,
                index,
                "available" if accepted else "terminal_error",
                payload=review_payload(publication_text[AGENTIC_CURATOR]),
            )
        if trial:
            trial.finish(publication_ref, "completed" if accepted else "failed")
        return {
            "publication_text": publication_text,
            "reviewed": int(accepted),
            "reused": 0,
            "failed": int(not accepted),
        }
