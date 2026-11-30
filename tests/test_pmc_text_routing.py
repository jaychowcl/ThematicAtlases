"""Run-local migration and provider routing for open-access publication text."""

import json
import time

import pytest
import requests

from ThematicAtlases.checkpoint import CheckpointStore
from ThematicAtlases.integrations.europe_pmc import (
    EuropePMCWrapper,
    PUBLICATION_TEXT_CONTRACT_VERSION,
)
from ThematicAtlases.runtime.evidence import reference_text, referenced_text


class Response:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def http_error(code, url, retry_at=None):
    response = requests.Response()
    response.status_code = code
    response.url = url
    response._thematic_atlases_retry_at = retry_at
    return requests.HTTPError(str(code), response=response)


def paper(number, **values):
    return {
        "source": "MED",
        "epmc_id": str(number),
        "pmcid": f"PMC{number}",
        "abstractText": "Abstract evidence GSE19567.",
        **values,
    }


def saved_text(publication, **extra):
    return {
        "contract_version": PUBLICATION_TEXT_CONTRACT_VERSION,
        "publication": publication,
        "extraction_enabled": True,
        "extraction_complete": True,
        "records": [],
        **extra,
    }


def bioc(pmc="PMC12", doc_id="unknown"):
    return [
        {
            "documents": [
                {
                    "id": doc_id,
                    "passages": [
                        {
                            "infons": {
                                "type": "front",
                                "article-id_pmcid": pmc,
                                "article-id_pmid": "12",
                            }
                        },
                        {
                            "infons": {"type": "abstract", "section_type": "ABSTRACT"},
                            "text": "Summary.",
                        },
                        {
                            "infons": {"type": "title_1", "section_type": "METHODS"},
                            "text": "Materials and methods",
                        },
                        {
                            "infons": {"type": "paragraph", "section_type": "METHODS"},
                            "text": "We reanalysed cohort GSE20101.",
                        },
                        {
                            "infons": {"type": "paragraph", "section_type": "RESULTS"},
                            "text": "The cohorts differed.",
                        },
                        {
                            "infons": {"type": "ref", "section_type": "REF"},
                            "text": "Citation only GSE99999.",
                        },
                    ],
                }
            ]
        }
    ]


class Provider:
    def __init__(self, *, hits=(), body=None):
        self.calls = []
        self.hits = hits
        self.body = body

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/search"):
            if isinstance(self.hits, Exception):
                raise self.hits
            return Response({"resultList": {"result": self.hits}})
        if url.endswith("/fullTextXML"):
            raise http_error(500, url)
        if "/BioC_json/" in url:
            if isinstance(self.body, BaseException):
                raise self.body
            return Response(self.body)
        pytest.fail(f"Unexpected provider route {url}")


def test_new_search_records_retain_access_and_non_oa_preserves_abstract_and_dataset_links(
    tmp_path,
):
    provider = Provider()
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    hit = {
        "source": "MED",
        "id": "12",
        "pmcid": "PMC12",
        "isOpenAccess": "N",
        "abstractText": "Deposited GSE19567.",
    }
    publication = wrapper._publication_from_hit("fibrosis", hit)
    store = CheckpointStore(tmp_path / "trace.sqlite")
    [result] = wrapper.collect_publication_texts([publication], checkpoint_store=store)
    assert publication["isOpenAccess"] == "N"
    assert provider.calls == []
    assert (result["full_text_status"], result["text_source"]) == (
        "not_open_access",
        "abstractText",
    )
    assert store.get("publication_text", "MED:12")["status"] == "available"
    assert [r["datalink_id"] for r in wrapper.accessions_from_fulltexts([result])] == [
        "GSE19567"
    ]
    links = [{"datalink_id": "GSE12345", "publications": [publication]}]
    assert wrapper._accessions_with_enriched_publications(links, [result])[0][
        "publications"
    ] == [result]
    [empty] = wrapper.collect_publication_texts(
        [paper(13, abstractText="", isOpenAccess="N")], checkpoint_store=store
    )
    assert empty["text_source"] == "none"
    assert store.get("publication_text", "MED:13")["status"] == "no_data"


def test_batch_legacy_resume_preserves_pages_success_and_uses_bioc_directly(tmp_path):
    store = CheckpointStore(tmp_path / "trace.sqlite")
    old = paper(
        15,
        text_source="fullTextXML",
        full_text_status="available",
        text="Existing full narrative.",
    )
    store.put("publication_text", "MED:15", 8, "available", payload=saved_text(old))
    reference = reference_text(store, "existing", {**old, "checkpoint_key": "MED:15"})
    old_row = store.get("publication_text", "MED:15")
    publications = [paper(11), paper(12), paper(14), paper(15)]
    store.put(
        "query_pages", "frozen", 0, "available", payload={"publications": publications}
    )
    page = store.get("query_pages", "frozen")
    for ordinal, p in enumerate(publications[:3]):
        key = "MED:" + p["epmc_id"]
        store.put(
            "publication_text",
            key,
            ordinal,
            "terminal_error" if ordinal == 1 else "retryable_error",
            payload=saved_text(
                {**p, "text_source": "abstractText", "full_text_status": "error"}
            ),
            error=json.dumps(
                {
                    "provider": "Europe_PMC",
                    "http_status": 500,
                    "item_id": key,
                    "location": f"https://www.ebi.ac.uk/europepmc/webservices/rest/{p['pmcid']}/fullTextXML",
                }
            ),
        )
    hits = [
        {"source": "MED", "id": "12", "pmcid": "PMC12", "isOpenAccess": "Y"},
        {"source": "MED", "id": "11", "pmcid": "PMC11", "isOpenAccess": "N"},
        {"source": "MED", "id": "14", "pmcid": "PMC88", "isOpenAccess": "N"},
    ]
    provider = Provider(hits=hits, body=bioc())
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    result = wrapper.collect_publication_texts(publications, checkpoint_store=store)
    assert [p["text_source"] for p in result] == [
        "abstractText",
        "ncbiBioC",
        "abstractText",
        "fullTextXML",
    ]
    assert [c[0].rsplit("/", 1)[-1] for c in provider.calls] == ["search", "unicode"]
    assert "EXT_ID:15" not in provider.calls[0][1]["params"]["query"]
    assert result[2]["full_text_status"] == "eligibility_unknown"
    assert store.get("publication_text", "MED:14")["status"] == "retryable_error"
    assert store.get("publication_text", "MED:15") == old_row
    assert store.get("query_pages", "frozen") == page
    assert referenced_text(store, reference)["text"] == old["text"]
    assert [
        s["title"] for s in wrapper.publication_text_sections(result[1]["text"])
    ] == ["Abstract", "Materials and methods", "Results"]
    assert wrapper.accessions_from_fulltexts([result[1]])[0]["discovery_sources"] == [
        "fulltext_regex"
    ]
    assert [
        r["datalink_id"]
        for r in store.get("publication_text", "MED:12")["payload"]["records"]
    ] == ["GSE20101"]
    assert "Citation only" not in result[1]["text"]
    calls = list(provider.calls)
    wrapper.collect_publication_texts(publications, checkpoint_store=store)
    assert provider.calls == calls


@pytest.mark.parametrize(
    "body",
    [
        bioc("PMC99"),
        [],
        [{"documents": []}],
        "No result",
        [
            {
                "documents": [
                    {
                        "id": "12",
                        "passages": [
                            {
                                "infons": {
                                    "section_type": "ABSTRACT",
                                    "type": "abstract",
                                },
                                "text": "Just an abstract.",
                            }
                        ],
                    }
                ]
            }
        ],
    ],
)
def test_invalid_or_abstract_only_bioc_never_supplies_full_text(tmp_path, body):
    provider = Provider(body=body)
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    store = CheckpointStore(tmp_path / "trace.sqlite")
    [result] = wrapper.collect_publication_texts(
        [paper(12, isOpenAccess="Y")], checkpoint_store=store
    )
    assert [c[0].rsplit("/", 1)[-1] for c in provider.calls] == [
        "fullTextXML",
        "unicode",
    ]
    assert result["text_source"] == "abstractText"
    assert result["full_text_status"] != "available"
    row = store.get("publication_text", "MED:12")
    assert row["status"] == "retryable_error"  # Europe PMC can still recover.
    assert set(row["payload"]["pmc_text_attempts"]) == {"fullTextXML", "ncbiBioC"}


def test_bioc_retry_after_survives_restart_and_provider_failure_is_checkpointed(
    tmp_path,
):
    future = time.time() + 3600
    provider = Provider(body=KeyboardInterrupt())
    store = CheckpointStore(tmp_path / "trace.sqlite")
    pub = paper(12, isOpenAccess="Y")
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    with pytest.raises(KeyboardInterrupt):
        wrapper.collect_publication_texts([pub], checkpoint_store=store)
    provider.body = http_error(429, "https://www.ncbi.nlm.nih.gov/", future)
    [result] = wrapper.collect_publication_texts([pub], checkpoint_store=store)
    assert result["text_source"] == "abstractText"
    row = store.get("publication_text", "MED:12")
    assert row["payload"]["pmc_text_attempts"]["ncbiBioC"]["next_retry_at"] == future
    assert sum("/fullTextXML" in url for url, _ in provider.calls) == 1
    wrapper.collect_publication_texts([pub], checkpoint_store=store)
    assert sum("BioC_json" in url for url, _ in provider.calls) == 2


def test_batched_backfill_matches_pmc_source_and_caps_each_lookup(tmp_path):
    store = CheckpointStore(tmp_path / "trace.sqlite")
    pubs = [paper(i) for i in range(1, 161)]
    pubs.append({"source": "PMC", "epmc_id": "PMC1001", "abstractText": "Text."})
    hits = [
        {"source": "MED", "id": str(i), "pmcid": f"PMC{i}", "isOpenAccess": "N"}
        for i in range(1, 161)
    ]
    # Some PMC-source lite hits have the PMC identifier only in id.
    hits.append({"source": "PMC", "id": "PMC1001", "isOpenAccess": "N"})
    provider = Provider(hits=list(reversed(hits)))
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    enriched = wrapper.collect_publication_texts(pubs, checkpoint_store=store)
    assert [c[1]["params"]["pageSize"] for c in provider.calls] == [160, 1]
    assert "SRC:PMC" in provider.calls[-1][1]["params"]["query"]
    assert all(p["full_text_status"] == "not_open_access" for p in enriched)


def test_failed_access_lookup_retries_after_cooldown(tmp_path, monkeypatch):
    from ThematicAtlases.integrations import pmc_text

    clock = [time.time()]
    monkeypatch.setattr(pmc_text.time, "time", lambda: clock[0])
    store = CheckpointStore(tmp_path / "t.sqlite")
    provider = Provider(hits=http_error(429, "https://www.ebi.ac.uk/", clock[0] + 600))
    wrapper = EuropePMCWrapper(request_policy=provider, request_delay=0)
    for _ in range(2):
        [result] = wrapper.collect_publication_texts(
            [paper(12)], checkpoint_store=store
        )
        assert result["full_text_status"] == "eligibility_unknown"
    assert len(provider.calls) == 1
    assert (
        store.get("publication_text", "MED:12")["payload"]["next_retry_at"]
        == clock[0] + 600
    )
    clock[0] += 601
    provider.hits = [
        {"id": "12", "source": "MED", "pmcid": "PMC12", "isOpenAccess": "N"}
    ]
    [result] = wrapper.collect_publication_texts([paper(12)], checkpoint_store=store)
    assert result["full_text_status"] == "not_open_access"
    assert len(provider.calls) == 2


@pytest.mark.parametrize(
    "doc_id,explicit", [("12", None), ("PMC12", "12"), ("unknown", "PMC12")]
)
def test_bioc_identifiers_and_links(doc_id, explicit):
    from ThematicAtlases.integrations.pmc_text import bioc_narrative

    payload = bioc(explicit, doc_id)
    passages = payload[0]["documents"][0]["passages"]
    passages[-2]["infons"]["href"] = (
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE3322"
    )
    text, links = bioc_narrative(payload, "PMC12", "12")
    assert "GSE20101" in text
    assert links == [passages[-2]["infons"]["href"]]


def test_bioc_recovery_replaces_only_changed_review_inputs(tmp_path):
    from ThematicAtlases.filterer.filterer import AtlasFilterer
    from ThematicAtlases.filterer.review import PublicationTextReviewer

    class Reviewer:
        def __init__(self):
            self.calls = 0

        def review_relevancy(self, **kwargs):
            self.calls += 1
            return {"judgement": "relevant", "reason": "matches"}

    store = CheckpointStore(tmp_path / "t.sqlite")
    pubs = [paper(12, isOpenAccess="Y"), paper(13, isOpenAccess="N")]
    owner, reviewer = AtlasFilterer(), Reviewer()
    old = {
        owner.publication_text_ref(p): {
            "text": p["abstractText"],
            "text_source": "abstractText",
            "full_text_status": "error",
            "checkpoint_key": "MED:" + p["epmc_id"],
        }
        for p in pubs
    }
    contexts = {}
    review = PublicationTextReviewer()

    def evaluate(texts):
        return review.review_publication_texts(
            publication_texts=texts,
            contexts=contexts,
            theme="fibrosis",
            reviewer=reviewer,
            checkpoint_store=store,
        )

    prior = evaluate(old)
    assert reviewer.calls == 2
    # The original review created text refs. Reproduce the actual failed XML state before recovery.
    for p in pubs:
        store.put(
            "publication_text",
            "MED:" + p["epmc_id"],
            1,
            "retryable_error",
            payload=saved_text(
                {
                    **p,
                    "text": p["abstractText"],
                    "text_source": "abstractText",
                    "full_text_status": "error",
                }
            ),
        )
    w = EuropePMCWrapper(request_policy=Provider(body=bioc()), request_delay=0)
    w.collect_publication_texts(pubs, checkpoint_store=store)
    current = owner.collect_publication_texts(
        [{"publications": pubs}], publication_texts=prior, checkpoint_store=store
    )
    assert current[owner.publication_text_ref(pubs[0])]["text_source"] == "ncbiBioC"
    assert "agentic_curator" not in current[owner.publication_text_ref(pubs[0])]
    evaluate(current)
    assert reviewer.calls == 3
