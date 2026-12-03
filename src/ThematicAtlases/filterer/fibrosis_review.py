"""Project dataset-focused decisions using the same scientific checks as the reviewer."""
from copy import deepcopy

from agentic_curator.curators.thematic_reviewer import fibrosis_policy
from agentic_curator.curators.thematic_reviewer.grounding import publication_passages
from ThematicAtlases.runtime.conversion_records import record_package


def decision(assessment, catalog, title=None, text=None, saved_passages=None):
    try:
        fibrosis_policy.verify_assessment(assessment, catalog, title=title, publication_text=text,
                                          saved_passages=saved_passages)
    except (KeyError, TypeError, ValueError):
        return "uncertain"
    return assessment["decision"]


def reconcile(records, publications):
    """Recheck original evidence before pruning. Historical receipts stay immutable."""
    from collections import defaultdict
    from ThematicAtlases.filterer.filterer import AtlasFilterer
    studies = {row.get("datalink_id"): row for row in records}
    by_paper = defaultdict(set)
    for key, row in studies.items():
        for pub in row.get("publications", ()):
            by_paper[AtlasFilterer.publication_text_ref(pub)].add(key)
    catalogs = {}
    incomplete = set()
    held = {ref for ref, keys in by_paper.items() if any(
        'collection_evidence' in studies[key] and studies[key]['collection_evidence'].get('state') != 'complete'
        for key in keys)}
    result = dict(publications)
    for ref, paper in publications.items():
        prior = paper.get("agentic_curator")
        if not isinstance(prior, dict) or prior.get("review_status") != "completed":
            continue
        if ref in held:
            result[ref] = {key:value for key,value in paper.items() if key != 'agentic_curator'}
            result[ref]['review_deferred_reason'] = 'incomplete linked study collection'
            continue
        review = deepcopy(prior)
        assessments = review.get("accession_assessments") or []
        text = paper.get("text") or paper.get("abstractText") or paper.get("abstract") or ""
        spans = None
        witnesses = []
        for assessment in assessments:
            accession = assessment.get("accession")
            if accession not in catalogs:
                row = studies.get(accession, {})
                package = record_package(row)
                outcome = (row.get('metadata_conversion') or {}).get('outcome') or {}
                native = row.get('metadata_operation_status') or {}
                if (not package or row.get('metadata_status') != 'available' or
                        (native or outcome).get('completeness') != 'complete'):
                    incomplete.add(accession)
                catalogs[accession] = [{"accession": accession, "fibrosis_evidence": fibrosis_policy.project(accession, package)}]
            checked = ('uncertain' if accession in incomplete else
                       decision(assessment, catalogs[accession], paper.get("title"), text))
            if checked != assessment.get("decision"):
                assessment.update(decision="uncertain", confidence="low", exclusion_basis="none",
                                  reason="The saved source assertions do not establish a decision under the fibrosis policy.")
                for criterion in assessment.get("criteria", ()):
                    criterion.update(status="uncertain", evidence=None)
            if checked in {"qualifies", "exclude"}:
                for criterion in assessment["criteria"]:
                    evidence = criterion.get("evidence") or {}
                    if evidence.get("source_kind") != "publication_text":
                        continue
                    if spans is None:
                        spans = publication_passages(text)
                    source = evidence["source_id"]
                    passage = text if source == "publication_text" else spans.get(source, "")
                    # Carry only the verified excerpt needed by a native reader.
                    if evidence["quote"] in passage:
                        witness = dict(source_id=source, quote=evidence["quote"], accession=accession,
                                       evidence_type="verified_fibrosis_passage", source_kind="publication_text")
                        if witness not in witnesses:
                            witnesses.append(witness)
        missing = by_paper[ref] - {a["accession"] for a in assessments}
        derived = fibrosis_policy.paper_judgement([a["decision"] for a in assessments] +
                                                  ["uncertain"] * len(missing))
        if derived != review.get("judgement"):
            review.update(reasoning="Determined from verified study assessments.", confidence="low")
        review["judgement"] = derived
        review["accessions_to_remove"] = [a for a in review.get("accessions_to_remove", ())
                                         if any(v["accession"] == a.get("accession") and v["decision"] == "exclude" for v in assessments)]
        review["evidences"] = [v for v in review.get("evidences", ()) if v.get("evidence_type") != "verified_fibrosis_passage"] + witnesses
        result[ref] = {**paper, "agentic_curator": review}
    return result


def association(publication, dataset, catalog):
    review = publication.review
    if review is None:
        return "unreviewed"
    if review.status and review.status.execution.value in {"failed", "degraded"}:
        return "failed_review"
    if review.judgement is None:
        return "unreviewed"
    if (not dataset.metadata or not dataset.metadata_status or dataset.metadata_status.completeness.value != 'complete'
            or not review.status or review.status.validation.value != 'valid' or review.status.completeness.value != 'complete'):
        return 'uncertain'
    for assessment in review.accession_assessments:
        if assessment.get("accession") == dataset.dataset_id:
            passages = {}
            for item in review.evidence:
                if item.get("evidence_type") == "verified_fibrosis_passage" and item.get("accession") == dataset.dataset_id:
                    key = item["source_id"]
                    passages[key] = passages.get(key, "") + "\n" + item["quote"]
            value = decision(assessment, catalog, publication.title, publication.abstract, passages)
            return {"qualifies":"validated_relevant", "exclude":"not_relevant"}.get(value, "uncertain")
    return "uncertain"


def associations(dataset, publications):
    acc = dataset.dataset_id
    catalog = [{"accession":acc, "fibrosis_evidence":fibrosis_policy.project(acc, dataset.metadata)}]
    return {key: association(publications[key], dataset, catalog) for key in dataset.publication_ids}
