"""Europe PMC access lookup and identity-checked NCBI BioC narrative recovery."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
import json
import re
import time
import xml.etree.ElementTree as ET

import requests
from meta_standards_converter.helpers.request_helper import HostRequestCooldownDeferred

from ThematicAtlases.checkpoint import CheckpointItemLockTimeout, is_retryable_error
from ThematicAtlases.runtime_contracts import safe_error_json
from ThematicAtlases.wrappers.publication_policy import access_flag


BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
ACCESS_BATCH_SIZE = 160
ACCESS_CACHE_KEY = "pmc_xml_eligibility_v1"
SECTION_DELIMITER_TEMPLATE = "<<<THEMATIC_ATLASES_SECTION:title={title}>>>"
PROVIDER_ERRORS = (
    requests.RequestException,
    HostRequestCooldownDeferred,
    ET.ParseError,
    ValueError,
)


def pmcid(value):
    match = re.fullmatch(r"(?:PMC)?([0-9]+)", str(value or "").strip(), re.IGNORECASE)
    return "PMC" + match[1] if match else ""


def publication_pmcid(publication):
    value = publication.get("pmcid") or ""
    if not value and (
        publication.get("source") == "PMC"
        or str(publication.get("epmc_id", "")).upper().startswith("PMC")
    ):
        value = publication.get("epmc_id")
    return pmcid(value)


def identity(publication):
    source = str(publication.get("source") or "").upper()
    ext_id = str(publication.get("epmc_id") or "").upper()
    if source == "PMC":
        ext_id = pmcid(ext_id)
    return source, ext_id, publication_pmcid(publication)


def _unknown(reason, retry_at=None):
    return {
        "flag": "unknown",
        "reason": reason,
        "next_retry_at": retry_at or time.time() + 3600,
    }


def _lookup_batch(policy, url, identities):
    clauses = []
    for source in ("MED", "PMC"):
        terms = ["EXT_ID:" + ext for src, ext, _ in identities if src == source]
        if terms:
            clauses.append(f"(SRC:{source} AND ({' OR '.join(terms)}))")
    params = {
        "query": " OR ".join(clauses),
        "format": "json",
        "resultType": "lite",
        "pageSize": len(identities),
    }
    try:
        data = policy.get(url, params=params).json()
        result_list = data.get("resultList") if isinstance(data, dict) else None
        hits = result_list.get("result") if isinstance(result_list, dict) else None
        if not isinstance(hits, list):
            raise ValueError("Missing Europe PMC search result list")
    except PROVIDER_ERRORS as error:
        retry_at = _retry_at(error)
        return {key: _unknown("access_lookup_failed", retry_at) for key in identities}
    flags = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        key = identity({**hit, "epmc_id": hit.get("id")})
        flags.setdefault(key, set()).add(access_flag(hit.get("isOpenAccess")))
    result = {}
    for key in identities:
        values = flags.get(key, set())
        flag = next(iter(values)) if len(values) == 1 else ""
        result[key] = {"flag": flag} if flag else _unknown("no_matching_access_flag")
    return result


def lookup_access(publications, policy, url, store):
    """Persist only resolved identities and dated lookup gaps, in batches under a run lock."""
    keys = list(
        dict.fromkeys(
            identity(p)
            for p in publications
            if publication_pmcid(p) and not access_flag(p.get("isOpenAccess"))
        )
    )
    if not keys:
        return {}
    result = {}
    for start in range(0, len(keys), ACCESS_BATCH_SIZE):
        chunk = keys[start : start + ACCESS_BATCH_SIZE]
        try:
            with (
                store.item_lock("pmc_xml_eligibility", "lookup")
                if store
                else nullcontext()
            ):
                cache = store.get_meta(ACCESS_CACHE_KEY, {}) if store else {}
                pending = []
                changes = {}
                for key in chunk:
                    source, ext, _ = key
                    cached = cache.get("|".join(key), {})
                    if (
                        access_flag(cached.get("flag"))
                        or cached.get("next_retry_at", 0) > time.time()
                    ):
                        result[key] = cached
                    elif (source == "MED" and ext.isascii() and ext.isdigit()) or (
                        source == "PMC" and ext
                    ):
                        pending.append(key)
                    else:
                        changes[key] = _unknown("unmatched_publication_identity")
                if pending:
                    changes.update(_lookup_batch(policy, url, pending))
                if changes and store:
                    cache.update({"|".join(k): v for k, v in changes.items()})
                    store.set_meta(ACCESS_CACHE_KEY, cache)
                result.update(changes)
        except CheckpointItemLockTimeout:
            result.update(
                {key: _unknown("access_lookup_busy", time.time() + 60) for key in chunk}
            )
    return result


def _retry_at(error):
    return getattr(error, "retry_at", None) or getattr(
        getattr(error, "response", None), "_thematic_atlases_retry_at", None
    )


def _document_matches(doc, wanted, expected_pmid):
    passages = doc.get("passages")
    if not isinstance(passages, list) or any(not isinstance(p, dict) for p in passages):
        return False
    infos = [
        doc.get("infons"),
        *(
            p.get("infons")
            for p in passages
            if isinstance(p.get("infons"), dict)
            and p["infons"].get("type") != "ref"
            and p["infons"].get("section_type") != "REF"
        ),
    ]
    infos = [info for info in infos if isinstance(info, dict)]
    explicit = {
        pmcid(info[key])
        for info in infos
        for key in ("article-id_pmcid", "article-id_pmc")
        if info.get(key)
    }
    pmids = {
        str(info["article-id_pmid"]) for info in infos if info.get("article-id_pmid")
    }
    document_id = pmcid(doc.get("id"))
    if explicit and explicit != {wanted}:
        return False
    if expected_pmid and pmids and pmids != {expected_pmid}:
        return False
    if document_id and document_id != wanted:
        return False
    return bool(explicit or document_id == wanted)


def bioc_narrative(payload, wanted, expected_pmid=""):
    """Select by article identity and preserve ordered headings, paragraphs and dataset URLs."""
    collections = payload if isinstance(payload, list) else [payload]
    documents = [
        doc
        for collection in collections
        if isinstance(collection, dict)
        if isinstance(collection.get("documents"), list)
        for doc in collection["documents"]
        if isinstance(doc, dict) and _document_matches(doc, wanted, expected_pmid)
    ]
    if len(documents) != 1:
        raise ValueError("BioC response has no unique matching PMC document")
    document = documents[0]
    blocks = []
    links = {}
    previous_section = heading = ""
    has_body = False
    for passage in document["passages"]:
        info = passage.get("infons") or {}
        if not isinstance(info, dict):
            raise ValueError("Invalid BioC passage metadata")
        kind = str(info.get("type", "")).lower()
        section = str(info.get("section_type", "")).upper()
        if kind == "ref" or section in {"REF", "REFERENCES"}:
            continue
        value = passage.get("text")
        if not isinstance(value, str) or not value.strip():
            continue
        value = " ".join(value.split())
        if section != previous_section:
            previous_section, heading = section, section.capitalize() or "Text"
        if re.fullmatch(r"(?:abstract_)?title_[0-9]+", kind):
            heading = value.replace(">>>", "").strip()
            continue
        if (
            kind == "paragraph"
            and section
            and section
            not in {
                "ABSTRACT",
                "TITLE",
                "FRONT",
                "ACK_FUND",
                "AUTH_CONT",
                "COMP_INT",
                "FIG",
                "TABLE",
            }
        ):
            has_body = True
        if not blocks or blocks[-1][0] != heading:
            blocks.append((heading, []))
        blocks[-1][1].append(value)
        for link in re.findall(r"https?://[^\s<>\[\]\x22]+", value):
            links[link.rstrip(".,;:)")] = None
        for name in ("href", "url", "ext-link"):
            link = info.get(name)
            if isinstance(link, str) and link.startswith(("https://", "http://")):
                links[link] = None
    if not has_body:
        raise ValueError("BioC document has no narrative body paragraph")
    text = "\n\n".join(
        SECTION_DELIMITER_TEMPLATE.format(title=title) + "\n" + " ".join(parts)
        for title, parts in blocks
    )
    return text, list(links)


def legacy_xml_failure(checkpoint):
    if not checkpoint or checkpoint.get("status") not in {
        "retryable_error",
        "terminal_error",
    }:
        return None
    payload = checkpoint.get("payload") or {}
    pub = payload.get("publication") or {}
    if (
        payload.get("pmc_text_policy")
        or not publication_pmcid(pub)
        or pub.get("full_text_status") not in {"error", "unavailable"}
    ):
        return None
    try:
        info = json.loads(checkpoint.get("error") or "{}")
    except (ValueError, TypeError):
        return None
    if not isinstance(info, dict) or info.get("provider") not in {
        "Europe_PMC",
        "Europe PMC",
    }:
        return None
    retryable = (
        info.get("retry_category") == "retryable"
        or checkpoint["status"] == "retryable_error"
    )
    return {
        "status": "retryable_error" if retryable else "terminal_error",
        "error": checkpoint["error"],
        "error_type": info.get("error_type", "HTTPError"),
        "next_retry_at": payload.get("next_retry_at", 0),
        "http_status": info.get("http_status"),
    }


def pmc_retry_deferred(checkpoint, publication):
    payload = (checkpoint or {}).get("payload") or {}
    if (
        not payload.get("pmc_text_policy")
        or checkpoint.get("error_type") == "ManualRetry"
    ):
        return False
    saved = payload.get("publication") or {}
    if saved.get("full_text_status") == "eligibility_unknown" and access_flag(
        publication.get("isOpenAccess")
    ):
        return False
    return (payload.get("next_retry_at") or 0) > time.time()


@dataclass
class PmcTextResult:
    publication: dict
    status: str = "available"
    error: str | None = None
    error_type: str | None = None
    retry_at: float | None = None
    attempts: dict = field(default_factory=dict)


def retrieve_pmc(wrapper, publication, eligibility, checkpoint, store):
    article = publication_pmcid(publication)
    flag = access_flag(eligibility.get("flag"))
    publication = {**publication, "isOpenAccess": flag or "unknown"}
    if flag != "Y":
        coverage = "not_open_access" if flag == "N" else "eligibility_unknown"
        fallback = wrapper._publication_with_fallback_text(publication, coverage)
        if flag == "N":
            return PmcTextResult(fallback)
        return PmcTextResult(
            fallback,
            "retryable_error",
            eligibility["reason"],
            "EligibilityUnknown",
            eligibility["next_retry_at"],
        )

    key = f"{publication.get('source', '')}:{publication.get('epmc_id', '')}"
    cache_key = "pmc_text_attempts:" + "|".join(identity(publication))
    payload = (checkpoint or {}).get("payload") or {}
    attempts = dict(payload.get("pmc_text_attempts") or {})
    if store:
        attempts.update(store.get_meta(cache_key, {}))
    legacy = payload.get("legacy_xml_failure") or legacy_xml_failure(checkpoint)
    if legacy:
        attempts.setdefault("fullTextXML", legacy)
    manual = (checkpoint or {}).get("error_type") == "ManualRetry"
    # A saved primary failure deserves one independent fallback before replaying the primary.
    skip_primary = "fullTextXML" in attempts and "ncbiBioC" not in attempts
    for source in ("fullTextXML", "ncbiBioC"):
        previous = attempts.get(source, {})
        if (
            source == "fullTextXML"
            and skip_primary
            or previous.get("next_retry_at", 0) > time.time()
            or previous.get("status") == "terminal_error"
            and not manual
        ):
            continue
        try:
            if source == "fullTextXML":
                text, links = wrapper._text_and_links_from_xml(
                    wrapper._full_text_xml(epmc_id=article)
                )
                if not text:
                    raise ValueError("Empty Europe PMC article")
            else:
                data = wrapper._request_policy.get(
                    BIOC_URL.format(pmcid=article)
                ).json()
                expected = publication.get("pmid") or (
                    publication.get("epmc_id")
                    if publication.get("source") == "MED"
                    else ""
                )
                text, links = bioc_narrative(data, article, str(expected or ""))
        except PROVIDER_ERRORS as error:
            retryable = is_retryable_error(error)
            attempts[source] = {
                "status": "retryable_error" if retryable else "terminal_error",
                "error": safe_error_json(
                    error,
                    provider="Europe PMC" if source == "fullTextXML" else "NCBI BioC",
                    stage="publication_text",
                    item_id=key,
                    retryable=retryable,
                ),
                "error_type": type(error).__name__,
                "http_status": getattr(
                    getattr(error, "response", None), "status_code", None
                ),
                "next_retry_at": (_retry_at(error) or time.time() + 300)
                if retryable
                else 0,
            }
            if store:
                store.set_meta(cache_key, attempts)
        else:
            attempts[source] = {"status": "available"}
            return PmcTextResult(
                {
                    **publication,
                    "text_source": source,
                    "text": text,
                    "full_text_links": links,
                    "full_text_status": "available",
                },
                attempts=attempts,
            )
    retryable = [a for a in attempts.values() if a["status"] == "retryable_error"]
    failure = (
        min(retryable, key=lambda a: a["next_retry_at"])
        if retryable
        else attempts["ncbiBioC"]
    )
    status = (
        "unavailable"
        if all(a.get("http_status") == 404 for a in attempts.values())
        else "error"
    )
    return PmcTextResult(
        wrapper._publication_with_fallback_text(publication, status),
        failure["status"],
        failure["error"],
        failure["error_type"],
        failure["next_retry_at"] or None,
        attempts,
    )
