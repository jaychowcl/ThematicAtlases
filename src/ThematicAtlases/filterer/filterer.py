from ThematicAtlases.stages.text import PublicationTextStage, PublicationTextRequest
import json
import logging

from ThematicAtlases.filterer.review import (
    ACCESSIONS,
    PUBLICATIONS,
    PUBLICATION_TEXTS,
    PUBLICATION_TEXT_REF,
    PublicationTextReviewer,
)
from ThematicAtlases.wrappers.epmc import EuropePMCWrapper

logger = logging.getLogger(__name__)


class AtlasFilterer:
    def __init__(
        self,
        epmc_wrapper_factory=None,
        publication_text_reviewer: PublicationTextReviewer | None = None,
    ):
        self._epmc_wrapper_factory = epmc_wrapper_factory or EuropePMCWrapper
        self._publication_text_reviewer = (
            publication_text_reviewer or PublicationTextReviewer()
        )

    @property
    def _accepts_conversion_references(self):
        """Injected filters and context builders normally receive public records."""
        return type(self) is AtlasFilterer and type(self._publication_text_reviewer) is PublicationTextReviewer

    def filter_jsons(
        self,
        jsons: dict | list[dict] | None = None,
        file: str | None = None,
        theme: str | None = None,
        review_filter: str = "none",
        review_strategy: str = "direct",
        reviewer=None,
        prune_accessions: bool = False,
        _review_progress_callback=None,
        _checkpoint_store=None,
        max_review_criteria: int = 12,
        _review_snapshot=None,
    ) -> dict:
        self._publication_text_reviewer.validate_options(
            theme=theme,
            review_filter=review_filter,
            strategy=review_strategy,
        )
        accession_records, publication_texts = self.filter_inputs(
            jsons=jsons,
            file=file,
        )

        logger.info("Atlas filter_jsons progress stage=collect-publication-texts")
        publication_texts = self.collect_publication_texts(
            jsons=accession_records,
            publication_texts=publication_texts,
            checkpoint_store=_checkpoint_store,
        )
        logger.info("Atlas filter_jsons progress stage=attach-publication-text-refs")
        accessions = self.accessions_with_publication_text_refs(
            jsons=accession_records,
            publication_texts=publication_texts,
        )
        if theme is not None:
            accessions, publication_texts = self.review_and_filter_publications(
                accessions=accessions,
                publication_texts=publication_texts,
                theme=theme,
                review_filter=review_filter,
                review_strategy=review_strategy,
                prune_accessions=prune_accessions,
                reviewer=reviewer,
                progress_callback=_review_progress_callback,
                review_snapshot=_review_snapshot,
                checkpoint_store=_checkpoint_store,
                max_review_criteria=max_review_criteria,
            )
        accessions_with_refs = sum(
            1
            for record in accessions
            if any(
                PUBLICATION_TEXT_REF in publication
                for publication in record.get(PUBLICATIONS, [])
            )
        )
        logger.info(
            "Atlas filter_jsons stats input_accessions=%s publication_texts=%s accessions_with_text_refs=%s",
            len(accession_records),
            len(publication_texts),
            accessions_with_refs,
        )

        return self.atlas_object(
            accessions=accessions,
            publication_texts=publication_texts,
        )

    def _load_json(self, file: str) -> dict | list:
        with open(file, encoding="utf-8") as handle:
            return json.load(handle)

    @staticmethod
    def publication_key(publication: dict) -> tuple:
        return (
            publication.get("source", ""),
            publication.get("epmc_id", ""),
            publication.get("pmid", ""),
            publication.get("pmcid", ""),
            publication.get("doi", ""),
        )

    @staticmethod
    def publication_text_ref(publication: dict) -> str:
        publication_text_ref = str(publication.get("publication_text_ref", "")).strip()

        if publication_text_ref:
            return publication_text_ref

        for key in ("pmid", "pmcid", "doi"):
            value = str(publication.get(key, "")).strip()

            if value:
                return value

        source = str(publication.get("source", "")).strip()
        epmc_id = str(publication.get("epmc_id", "")).strip()

        if source or epmc_id:
            return f"{source}:{epmc_id}"

        return ""

    def atlas_parts(
        self,
        jsons: dict | list[dict] | None = None,
    ) -> tuple[list[dict], dict]:
        if jsons is None:
            return [], {}

        if isinstance(jsons, list):
            return list(jsons), {}

        if isinstance(jsons, dict):
            return (
                list(jsons.get(ACCESSIONS, [])),
                dict(jsons.get(PUBLICATION_TEXTS, {})),
            )

        return [], {}

    def filter_inputs(
        self,
        jsons: dict | list[dict] | None,
        file: str | None,
    ) -> tuple[list[dict], dict]:
        accession_records, publication_texts = self.atlas_parts(jsons=jsons)

        if file is not None:
            file_accessions, file_publication_texts = self.atlas_parts(
                jsons=self._load_json(file=file)
            )
            accession_records.extend(file_accessions)
            publication_texts.update(file_publication_texts)

        return accession_records, publication_texts

    def collect_publication_texts(
        self,
        jsons: list[dict],
        publication_texts: dict | None = None,
        checkpoint_store=None,
    ) -> dict:
        return PublicationTextStage(self).run(PublicationTextRequest(
            jsons=jsons,
            publication_texts=publication_texts,
            checkpoint_store=checkpoint_store,
        )).publication_texts

    def accessions_with_publication_text_refs(
        self,
        jsons: list[dict],
        publication_texts: dict,
    ) -> list[dict]:
        accessions = [
            {
                **record,
                PUBLICATIONS: [
                    self.publication_with_text_ref(
                        publication=publication,
                        publication_texts=publication_texts,
                    )
                    for publication in record.get(PUBLICATIONS, [])
                ],
            }
            for record in jsons
        ]
        accessions_with_refs = sum(
            1
            for record in accessions
            if any(
                PUBLICATION_TEXT_REF in publication
                for publication in record.get(PUBLICATIONS, [])
            )
        )
        logger.info(
            "Atlas publication text reference stats input_accessions=%s accessions_with_text_refs=%s publication_texts=%s",
            len(jsons),
            accessions_with_refs,
            len(publication_texts),
        )
        return accessions

    def publication_with_text_ref(
        self,
        publication: dict,
        publication_texts: dict,
    ) -> dict:
        publication_ref = self.publication_text_ref(publication=publication)
        publication = {
            key: value
            for key, value in publication.items()
            if key not in {
                "text",
                "text_source",
                "full_text_status",
                "full_text_links",
            }
        }

        if publication_ref in publication_texts:
            publication[PUBLICATION_TEXT_REF] = publication_ref

        return publication

    def review_and_filter_publications(
        self,
        accessions: list[dict],
        publication_texts: dict,
        theme: str,
        review_filter: str,
        review_strategy: str = "direct",
        reviewer=None,
        progress_callback=None,
        checkpoint_store=None,
        prune_accessions: bool = False,
        max_review_criteria: int = 12,
        review_snapshot=None,
    ) -> tuple[list[dict], dict]:
        logger.info("Atlas filter_jsons progress stage=review-publication-texts")
        owner = self._publication_text_reviewer
        from ThematicAtlases.runtime import review_metadata, settled_review
        strict = review_metadata.required(checkpoint_store)
        trial = settled_review.settings(checkpoint_store)
        candidates = publication_texts
        if strict:
            if trial:
                proofs = {}
                for ref in publication_texts:
                    snapshot = settled_review.inspect_paper(checkpoint_store, ref)
                    if snapshot.ready:
                        proofs[ref] = snapshot.inputs["attempts"]
                    else:
                        settled_review.record_admission(checkpoint_store, [(ref, snapshot.reason)])
            else:
                proofs = review_metadata.eligible_proofs(checkpoint_store, publication_texts)
            candidates = {ref: text for ref, text in publication_texts.items() if ref in proofs}

        from agentic_curator.curators.thematic_reviewer import fibrosis_policy
        scientific = {"theme": theme} if fibrosis_policy.applies(theme) else {}

        def build_contexts(records):
            if not strict:
                return owner.publication_review_contexts(accessions=records, **scientific)
            contexts = owner.publication_review_contexts(
                accessions=review_metadata.select_publications(records, candidates), complete_metadata=True, **scientific)
            for ref in list(candidates):
                if not review_metadata.matches(checkpoint_store, contexts.get(ref, {}), proofs[ref]):
                    del candidates[ref]
            return contexts

        if review_snapshot is None:
            contexts = build_contexts(accessions)
        else:
            with review_snapshot.roster(candidates, lambda ref: owner._review_checkpoint_key(review_strategy, ref)) as observe:
                contexts = build_contexts(observe(accessions))
        review_options = dict(
            publication_texts=candidates,
            contexts=contexts,
            theme=theme,
            strategy=review_strategy,
            review_filter=review_filter,
            max_review_criteria=max_review_criteria,
            reviewer=reviewer,
            progress_callback=progress_callback,
        )
        if checkpoint_store is not None:
            review_options["checkpoint_store"] = checkpoint_store
        if review_snapshot is not None:
            review_options["review_snapshot"] = review_snapshot
        reviewed = self._publication_text_reviewer.review_publication_texts(**review_options)
        if trial and review_snapshot is not None:
            reviewed = settled_review.current_decisions(checkpoint_store, reviewed, contexts)
        if review_snapshot is not None:
            if strict:
                review_snapshot.defer(set(candidates) - reviewed.keys())
            review_snapshot.finish(accessions, reviewed)
        if trial:
            reviewed = settled_review.current_decisions(checkpoint_store, reviewed, contexts, include_sections=True)
        if strict:
            publication_texts = {
                ref: reviewed[ref] if ref in reviewed else {
                    **{k: v for k, v in text.items() if k != "agentic_curator"},
                    "review_deferred_reason": "complete_linked_study_metadata_required",
                } for ref, text in publication_texts.items()
            }
        else:
            publication_texts = reviewed
        logger.info("Atlas filter_jsons progress stage=filter-reviewed-publications")
        return self._publication_text_reviewer.filtered_result(
            accessions=accessions,
            publication_texts=publication_texts,
            review_filter=review_filter,
            prune_accessions=prune_accessions,
        )

    def atlas_object(self, accessions: list[dict], publication_texts: dict) -> dict:
        return {
            ACCESSIONS: accessions,
            PUBLICATION_TEXTS: publication_texts,
        }

    def _epmc_wrapper(self):
        return self._epmc_wrapper_factory()
