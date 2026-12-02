from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
import re
from urllib.parse import quote

from meta_standards_converter.miniml import iter_harmonized_values


FIXED_CHARACTERISTICS = {
    "tissues_organs": {"tissue", "organ", "organ part", "anatomical site"},
    "diseases_conditions": {"disease", "disease state", "condition", "diagnosis", "phenotype"},
}


def summary_path(atlas_path: str) -> Path:
    path = Path(atlas_path)
    stem = path.stem if path.suffix else path.name
    return path.with_name(f"{stem}.summary.json")


def build_atlas_summary(atlas: dict, atlas_path: str | None = None) -> dict:
    accessions = atlas.get("accessions", [])
    publication_texts = atlas.get("publication_texts", {})
    repositories = Counter(str(item.get("metadata_repository") or "unknown") for item in accessions)
    harmonization = Counter(
        str(item.get("ontology_harmonization_run_status") or "unknown")
        for item in accessions
    )
    status_axes = {
        "harmonization_execution_statuses": Counter(),
        "harmonization_completeness_statuses": Counter(),
        "harmonization_evidence_confidence_statuses": Counter(),
        "harmonization_validation_statuses": Counter(),
        "harmonization_publication_dispositions": Counter(),
    }
    for item in accessions:
        status = item.get("ontology_harmonization_status")
        status = status if isinstance(status, dict) else {}
        for output_name, field_name in (
            ("harmonization_execution_statuses", "execution"),
            ("harmonization_completeness_statuses", "completeness"),
            ("harmonization_evidence_confidence_statuses", "evidence_confidence"),
            ("harmonization_validation_statuses", "validation"),
            ("harmonization_publication_dispositions", "publication"),
        ):
            status_axes[output_name][str(status.get(field_name) or "unknown")] += 1
    reviews = Counter()
    for item in publication_texts.values():
        review = item.get("agentic_curator", {}) if isinstance(item, dict) else {}
        judgement = review.get("judgement") if isinstance(review, dict) else None
        reviews['failed' if review.get('review_status') == 'failed' else _normalized(judgement) or "unreviewed"] += 1

    publication_keys = set()
    for accession in accessions:
        for publication in accession.get("publications", []):
            publication_keys.add(
                publication.get("publication_text_ref")
                or publication.get("pmid")
                or publication.get("pmcid")
                or publication.get("doi")
                or f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"
            )

    scientific = _scientific_profile(accessions)
    return {
        "schema_version": "1.1",
        "atlas_path": atlas_path,
        "counts": {
            "accessions": len(accessions),
            "publications": len(publication_keys),
            "publication_texts": len(publication_texts),
        },
        "repositories": dict(sorted(repositories.items())),
        "review_judgements": dict(sorted(reviews.items())),
        "harmonization_run_statuses": dict(sorted(harmonization.items())),
        **{
            name: dict(sorted(counter.items()))
            for name, counter in status_axes.items()
        },
        "scientific_profile": scientific,
    }


def _scientific_profile(accessions: list[dict]) -> dict:
    counts = {name: Counter() for name in ("organisms", "sample_sources", "tissues_organs", "diseases_conditions", "platform_technologies")}
    unknown = Counter()
    observed: dict[str, Counter] = defaultdict(Counter)
    harmonized: dict[str, Counter] = defaultdict(Counter)
    identifiers = Counter()
    missing_identifiers = 0
    unresolved_identifiers = 0
    samples_total = 0
    samples_analysis = 0
    samples_context = 0
    from meta_standards_converter.miniml import sample_role

    packages = ((accession, package) for accession in accessions
                for package in metadata_packages(accession.get('accession_metadata')))
    for accession, metadata in packages:
        platforms = _platforms(metadata)
        samples = metadata.get("sample", [])
        if isinstance(samples, dict):
            samples = [samples]
        if not isinstance(samples, list):
            continue
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            samples_total += 1
            if sample_role(metadata, sample.get("iid")) == "context":
                samples_context += 1
            else:
                samples_analysis += 1
            identifier = sample_identity(sample, accession, package=metadata)
            if identifier:
                identifiers[identifier] += 1
            elif str(sample.get('iid') or '').strip():
                unresolved_identifiers += 1
            else:
                missing_identifiers += 1
            values = {name: set() for name in counts}
            characteristics: dict[str, set[str]] = defaultdict(set)
            annotations: dict[str, set[str]] = defaultdict(set)
            channels = sample.get("channel", [])
            if isinstance(channels, dict):
                channels = [channels]
            for channel in channels if isinstance(channels, list) else []:
                if not isinstance(channel, dict):
                    continue
                values["sample_sources"].update(_raw_field_values(channel, "source"))
                values["organisms"].update(_organism_values(channel))
                for tag, tag_values in _characteristics(channel).items():
                    characteristics[tag].update(tag_values)
                for annotation in iter_harmonized_values(channel.get('characteristics', [])):
                    annotations[_normalized(annotation.field)].add(str(annotation.value))
            for tag, tag_values in annotations.items():
                for value in tag_values:
                    harmonized[tag][value] += 1
            for tag, tag_values in characteristics.items():
                for value in tag_values:
                    observed[tag][value] += 1
                for category, tags in FIXED_CHARACTERISTICS.items():
                    if tag in tags:
                        values[category].update(tag_values)
            values["platform_technologies"].update(_sample_platforms(sample, platforms))
            for category, sample_values in values.items():
                if not sample_values:
                    unknown[category] += 1
                for value in sample_values:
                    counts[category][value] += 1

    return {
        "samples_total": samples_total,
        "samples_analysis": samples_analysis,
        "samples_context": samples_context,
        "sample_role_basis": "Unmarked legacy samples are analysis; context preserves shared experiments and is not RNA eligibility.",
        "distinct_sample_identifiers": len(identifiers),
        "sample_rows_without_identifiers": missing_identifiers,
        "sample_rows_with_unresolved_identity": unresolved_identifiers,
        "sample_identifier_overlap": dict(sorted((key, count) for key, count in identifiers.items() if count > 1)),
        "sample_identifier_unit": "global repository accession or study-qualified local sample identifier; overlap counts row occurrences",
        "biological_donors": None,
        "profile_value_basis": "source observations; derived characteristics reported separately",
        **{name: dict(sorted(counter.items())) for name, counter in counts.items()},
        "unknown_samples": {name: unknown[name] for name in counts},
        "observed_characteristics": {
            tag: dict(sorted(values.items())) for tag, values in sorted(observed.items())
        },
        "harmonized_characteristics": {
            tag: dict(sorted(values.items())) for tag, values in sorted(harmonized.items())
        },
    }


def metadata_packages(metadata):
    """Iterate the supported raw and native package collection shapes."""
    if isinstance(metadata, dict) and set(metadata) == {'packages'}:
        metadata = metadata['packages']
    if isinstance(metadata, dict):
        return [metadata]
    return [item for item in metadata if isinstance(item, dict)] if isinstance(metadata, list) else []


def sample_identity(sample, accession, *, package=None):
    """Resolve global accessions or scope source-local names to their study.

    This derived identity never changes the source iid or asserts donor identity.
    Names without an attributable study remain unresolved.
    """
    identifier = str(sample.get('iid') or '').strip()
    if not identifier:
        return None
    upper = identifier.upper()
    for namespace, pattern in (('geo', r'GSM[0-9]+'),
            ('biosample', r'(?:SAMN|SAMEA|SAMD)[0-9]+'),
            ('insdc-sample', r'(?:ERS|SRS|DRS)[0-9]+')):
        if re.fullmatch(pattern, upper):
            return f'{namespace}:{upper}'
    series = (package or {}).get('series') or {}
    study = series.get('iid') if isinstance(series, dict) else None
    if not str(study or '').strip() and isinstance(series, dict):
        declarations = series.get('accession') or []
        if not isinstance(declarations, list):
            declarations = [declarations]
        study = next((value for item in declarations
                      if (value := item.get('value') if isinstance(item, dict) else item)
                      and str(value).strip()), None)
    study = str(study or accession.get('datalink_id') or '').strip()
    if not study:
        return None
    from ThematicAtlases.repository_capabilities import RepositoryCapabilityRegistry
    try:
        namespace = RepositoryCapabilityRegistry().for_accession(study).repository_id
        study = study.upper()
    except ValueError:
        namespace = str(accession.get('accession_repository') or accession.get('metadata_repository') or 'unknown')
    return ':'.join(quote(part, safe='') for part in (namespace, study, identifier))


def _platforms(metadata: dict) -> dict[str, set[str]]:
    result = {}
    platforms = metadata.get("platform", [])
    if isinstance(platforms, dict):
        platforms = [platforms]
    for platform in platforms if isinstance(platforms, list) else []:
        if isinstance(platform, dict):
            key = str(platform.get("iid") or platform.get("id") or "")
            if key.strip():
                result[key] = set(_raw_field_values(platform, "technology"))
    return result


def _sample_platforms(sample: dict, platforms: dict[str, set[str]]) -> set[str]:
    refs = sample.get("platform_ref", [])
    if isinstance(refs, dict):
        refs = [refs]
    result = set()
    for ref in refs if isinstance(refs, list) else []:
        key = str(ref.get("ref") or "") if isinstance(ref, dict) else str(ref)
        if key.strip():
            result.update(platforms.get(key, set()))
    return result


def _organism_values(channel: dict) -> set[str]:
    organisms = channel.get("organism", [])
    if not isinstance(organisms, list):
        organisms = [organisms]
    result = set()
    for organism in organisms:
        if isinstance(organism, dict):
            result.update(_raw_field_values(organism, "name"))
            result.update(_raw_field_values(organism, "value"))
        elif _normalized(organism):
            result.add(str(organism).strip())
    return result


def _characteristics(channel: dict) -> dict[str, set[str]]:
    grouped: dict[str, set[str]] = defaultdict(set)
    items = channel.get("characteristics", [])
    if isinstance(items, dict):
        items = [items]
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name = _normalized(item.get("name"))
        if not name or name.startswith("hz "):
            continue
        values = _raw_field_values(item, "value")
        grouped[name].update(values)
    return dict(grouped)


def _field_values(item: dict, key: str) -> set[str]:
    annotated = _harmonized_values(item)
    nested = item.get(key)
    if not annotated and isinstance(nested, dict):
        annotated = _harmonized_values(nested)
    return annotated or _raw_field_values(item, key)


def _raw_field_values(item: dict, key: str) -> set[str]:
    value = item.get(key)
    if isinstance(value, list):
        values = value
    else:
        values = [value]
    result = set()
    for entry in values:
        if isinstance(entry, dict):
            entry = entry.get("value") or entry.get("name")
        if _normalized(entry):
            result.add(str(entry).strip())
    return result


def _harmonized_values(item: dict, fields: set[str] | None = None) -> set[str]:
    result: set[str] = set()
    normalized_fields = (
        {_normalized(field) for field in fields} if fields is not None else None
    )
    for value in iter_harmonized_values(item):
        field = _normalized(value.field)
        if normalized_fields is not None and field not in normalized_fields:
            continue
        if _normalized(value.value):
            result.add(str(value.value).strip())
    return result


def _normalized(value) -> str:
    return " ".join(str(value or "").lower().replace("_", " ").replace("-", " ").split())


def _native_accession_decision(assessment, review, publication, dataset):
    from agentic_curator.curators.thematic_reviewer.grounding import (
        EVIDENCE_CONTRACT_VERSION, qualifies_with_evidence, verify_evidence_reference,
    )
    decision = assessment.get("decision")
    if decision != "qualifies":
        return decision
    if not qualifies_with_evidence(assessment, [c.get("id") for c in getattr(review, "criteria_definitions", ())]):
        return "uncertain"
    if str(getattr(review, "evidence_contract_version", None)) == str(EVIDENCE_CONTRACT_VERSION):
        return decision
    # Earlier reviews did not certify ownership. Recheck the available native
    # sources, preserving the original decision when an exact source is absent.
    from ThematicAtlases.filterer.review import build_miniml_metadata_context
    context = build_miniml_metadata_context(getattr(dataset, "metadata", None), include_series_context=True)
    for criterion in assessment["criteria"]:
        try:
            verify_evidence_reference(criterion["evidence"], accession=dataset.dataset_id,
                title=getattr(publication, "title", None), publication_text=getattr(publication, "abstract", None),
                metadata=[{"accession": dataset.dataset_id, "context": context}])
        except ValueError:
            return "uncertain"
    return decision


def native_quality_summary(document):
    """Report retention, review evidence and mapping coverage as separate axes."""
    from agentic_curator.curators.thematic_reviewer import fibrosis_policy
    from ThematicAtlases.filterer.fibrosis_review import associations
    scientific = fibrosis_policy.applies(document.atlas.theme)
    association_counts = Counter()
    publications = {p.publication_id: p for p in document.publications}
    counts = dict(retained_candidates=len(document.datasets), validated_relevant=0,
                  uncertain=0, failed_review=0, unreviewed=0, not_relevant=0)
    targets = matched = unresolved = missing_ids = 0
    groups = set()
    for dataset in document.datasets:
        reviews = [publications[key].review for key in dataset.publication_ids]
        if any(r and r.status and r.status.execution.value in {'failed', 'degraded'} for r in reviews):
            category = 'failed_review'
        elif not reviews or any(r is None or r.judgement is None for r in reviews):
            category = 'unreviewed'
        elif any(r.status is None or r.status.validation.value != 'valid'
                 or r.status.completeness.value != 'complete'
                 or r.judgement.value == 'unsure' or (r.policy and r.policy.review_required)
                 for r in reviews):
            category = 'uncertain'
        elif scientific:
            category = 'uncertain'
        else:
            decisions = [[
                _native_accession_decision(a, r, publications[key], dataset)
                for a in r.accession_assessments if a.get('accession') == dataset.dataset_id
            ] for key, r in zip(dataset.publication_ids, reviews)]
            if all(values and set(values) == {'qualifies'} for values in decisions):
                category = 'validated_relevant'
            elif all(values and set(values) == {'exclude'} for values in decisions):
                category = 'not_relevant'
            else:
                category = 'uncertain'
        if scientific:
            values = list(associations(dataset, publications).values())
            association_counts.update(values)
            if values and category not in {"failed_review", "unreviewed"}:
                category = values[0] if len(set(values)) == 1 else "uncertain"
        counts[category] += 1
        if dataset.harmonization:
            for target in dataset.harmonization.targets:
                targets += 1
                matched += target.match is not None
                identifier = target.provenance.get('target_id')
                if identifier:
                    groups.add((dataset.dataset_id, identifier))
                else:
                    missing_ids += 1
        unresolved += sum(d.code == 'harmonization_projection_unresolved' for d in dataset.diagnostics)
    return {
        'dataset_review_counts': counts,
        **({'association_review_counts': {key: association_counts[key] for key in
            ('validated_relevant', 'uncertain', 'failed_review', 'unreviewed', 'not_relevant')}} if scientific else {}),
        'dataset_review_basis': 'Successful valid accession-specific qualifies decisions across linked reviews; publication relevance alone is insufficient. Uncertain, absent, conflicting or failed decisions prevent acceptance. This is not independently measured scientific accuracy.',
        'completed_dataset_count_basis': 'Legacy processing phase count; consult operation statuses and coverage for output quality.',
        'harmonization_coverage': {'projected_target_occurrences': targets, 'matched_occurrences': matched,
            'target_groups': len(groups), 'occurrences_without_target_id': missing_ids, 'unresolved_occurrences': unresolved,
            'match_fraction_of_projected': matched / targets if targets else None,
            'accuracy': None, 'accuracy_basis': 'Requires independently reviewed reference matches.'},
        'scientific_profile': _scientific_profile([{'datalink_id': d.dataset_id, 'accession_metadata': d.metadata}
                                                  for d in document.datasets]),
    }
