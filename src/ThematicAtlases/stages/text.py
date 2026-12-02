"""PublicationTextStage: a typed operation shared by caller-specific scheduling."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING
from .results import PublicationTextsResult
if TYPE_CHECKING:
    from ThematicAtlases.filterer.filterer import AtlasFilterer
from ThematicAtlases.filterer.review import PUBLICATIONS
from ThematicAtlases.integrations.pmc_text import legacy_xml_failure, pmc_retry_deferred
import logging
logger = logging.getLogger("ThematicAtlases.filterer.filterer")


@dataclass(frozen=True, kw_only=True)
class PublicationTextRequest:
    jsons: list[dict]
    publication_texts: dict | None = None
    checkpoint_store: Any = None


class PublicationTextStage:
    def __init__(self, owner: AtlasFilterer):
        self.owner = owner

    def run(self, request: PublicationTextRequest) -> PublicationTextsResult:
        return PublicationTextsResult(self._execute(
            jsons=request.jsons,
            publication_texts=request.publication_texts,
            checkpoint_store=request.checkpoint_store,
        ))

    def _execute(
        self,
        jsons: list[dict],
        publication_texts: dict | None = None,
        checkpoint_store=None,
    ) -> dict:
        import inspect
        stage_owner = self.owner
        from ThematicAtlases.runtime import settled_review
        if settled_review.settings(checkpoint_store):
            # Discovery owns all text requests and accession extraction on this trace.
            found = {}
            for row in jsons:
                for publication in row.get(PUBLICATIONS, []):
                    ref = stage_owner.publication_text_ref(publication)
                    key = f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"
                    item = checkpoint_store.get("publication_text", key)
                    if settled_review.settled_text(item):
                        pub = item["payload"]["publication"]
                        text = {k:pub[k] for k in ("text", "text_source", "full_text_status")}
                        if ref not in found or (text["full_text_status"] == "available" and found[ref]["full_text_status"] != "available"):
                            found[ref] = {**text, "checkpoint_key":key}
            return found
        publication_texts = dict(publication_texts or {})
        publications = []
        publication_index = {}

        for record in jsons:
            for publication in record.get(PUBLICATIONS, []):
                publication_ref = stage_owner.publication_text_ref(publication=publication)
                if checkpoint_store is not None:
                    key = f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"
                    saved = checkpoint_store.get("publication_text", key)
                    payload = (saved or {}).get("payload") or {}
                    needs_recovery = legacy_xml_failure(saved) or (
                        payload.get("pmc_text_policy") and saved["status"] in {"pending", "retryable_error"}
                        and not pmc_retry_deferred(saved, publication)
                    )
                    if needs_recovery:
                        publication_texts.pop(publication_ref, None)
                        publication = {k: v for k, v in publication.items()
                                       if k not in {"text", "text_source", "full_text_status", "full_text_links"}}
                    elif saved and (saved["status"] in {"available", "no_data", "terminal_error"} or payload.get("pmc_text_policy")):
                        current = {name: payload["publication"][name] for name in ("text", "text_source", "full_text_status")
                                   if name in (payload.get("publication") or {})}
                        publication = {**publication, **current}
                        if payload.get("pmc_text_policy") and publication_ref in publication_texts:
                            prior = publication_texts[publication_ref]
                            retained = prior if prior.get("text") == current.get("text") else {}
                            publication_texts[publication_ref] = {**retained, **current, "checkpoint_key": key}

                if publication_ref in publication_texts:
                    continue
                if (
                    publication.get("text_source")
                    or publication.get("full_text_status")
                ):
                    publication_texts[publication_ref] = {
                        **({"checkpoint_key": f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"} if checkpoint_store is not None and publication.get("epmc_id") else {}),
                    "text": publication.get("text", ""),
                        "text_source": publication.get("text_source", "none"),
                        "full_text_status": publication.get(
                            "full_text_status",
                            "unavailable",
                        ),
                    }
                    continue

                publication_key = stage_owner.publication_key(publication=publication)

                if publication_key not in publication_index:
                    publication_index[publication_key] = len(publications)
                    publications.append(publication)

        if not publications:
            logger.info(
                "Atlas publication text stats input_accessions=%s unique_publications=0 publication_texts=%s",
                len(jsons),
                len(publication_texts),
            )
            return publication_texts

        logger.info(
            "Atlas publication text progress unique_publications=%s",
            len(publications),
        )
        text_options = {"publications": publications}
        if checkpoint_store is not None:
            text_options["checkpoint_store"] = checkpoint_store
        wrapper = stage_owner._epmc_wrapper()
        if "extract_accessions" in inspect.signature(wrapper.collect_publication_texts).parameters:
            text_options["extract_accessions"] = False
        enriched_publications = wrapper.collect_publication_texts(**text_options)

        publication_texts.update(
            {
                publication_ref: {
                    **({"checkpoint_key": f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"} if checkpoint_store is not None and publication.get("epmc_id") else {}),
                    "text": publication.get("text", ""),
                    "text_source": publication.get("text_source", "none"),
                    "full_text_status": publication.get(
                        "full_text_status",
                        "unavailable",
                    ),
                }
                for publication in enriched_publications
                if (
                    publication_ref := stage_owner.publication_text_ref(
                        publication=publication
                    )
                )
            }
        )
        logger.info(
            "Atlas publication text stats input_accessions=%s unique_publications=%s publication_texts=%s",
            len(jsons),
            len(publications),
            len(publication_texts),
        )
        return publication_texts

