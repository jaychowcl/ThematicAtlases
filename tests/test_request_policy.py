import requests
import pytest
import multiprocessing
import time
import logging
from meta_standards_converter.helpers.request_helper import (
    HostRequestCooldownDeferred,
    HostRequestGate,
    RateLimitedRequester,
    RequestSettings,
)

from ThematicAtlases.infrastructure import RequestPolicy
from ThematicAtlases.infrastructure.http import (
    RequestSecurityError,
    ResponseSizeLimitError,
)


class Response:
    def __init__(self, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.raise_calls = 0

    def raise_for_status(self):
        self.raise_calls += 1

    def close(self):
        pass


class StreamingResponse(Response):
    def __init__(self, body, headers):
        super().__init__(200, headers)
        self.body = body

    def iter_content(self, chunk_size):
        yield self.body


class RecordingGate:
    def __init__(self):
        self.waits = []
        self.cooldowns = []

    def wait(self, key, **kwargs):
        self.waits.append((key, kwargs))
        return 0.25

    def defer(self, key, **kwargs):
        self.cooldowns.append((key, kwargs))
        return kwargs["delay_seconds"]


def _take_thematic_atlas_ncbi_slot(directory, barrier, output):
    def transport(**kwargs):
        output.put(time.monotonic())
        return Response(200)
    policy = RequestPolicy(
        max_retries=0,
        request_get=transport,
        host_gate=HostRequestGate(directory=directory),
        host_start_intervals={"eutils.ncbi.nlm.nih.gov": 0.05},
    )
    barrier.wait(timeout=5)
    policy.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi")


def _take_msc_ncbi_slot(directory, barrier, output):
    def transport(*args, **kwargs):
        output.put(time.monotonic())
        return Response(200)
    requester = RateLimitedRequester(
        service="ncbi_eutils",
        settings=RequestSettings(request_delay=0.05, max_retries=0),
        get=transport,
        host_gate=HostRequestGate(directory=directory),
    )
    barrier.wait(timeout=5)
    requester.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi")


def test_request_policy_retries_declared_status_with_retry_after():
    responses = [Response(429, {"Retry-After": "3"}), Response(200)]
    sleeps = []
    calls = []

    policy = RequestPolicy(
        timeout=12,
        max_retries=1,
        request_get=lambda **kwargs: calls.append(kwargs) or responses.pop(0),
        sleep=sleeps.append,
        allowed_hosts={"example.test"},
    )

    response = policy.get("https://example.test", params={"q": "lung"})

    assert response.status_code == 200
    assert sleeps == [3.0]
    assert calls == [
        {
            "url": "https://example.test",
            "params": {"q": "lung"},
            "timeout": 12,
            "allow_redirects": False,
            "stream": True,
        },
        {
            "url": "https://example.test",
            "params": {"q": "lung"},
            "timeout": 12,
            "allow_redirects": False,
            "stream": True,
        },
    ]


def test_request_policy_preserves_repeated_parameter_pairs():
    calls = []
    parameters = [
        ("dbfrom", "pubmed"),
        ("linkname", "pubmed_gds"),
        ("id", "1"),
        ("id", "2"),
    ]
    policy = RequestPolicy(
        max_retries=0,
        request_get=lambda **kwargs: calls.append(kwargs) or Response(),
        allowed_hosts={"example.test"},
    )

    policy.get("https://example.test/elink.fcgi", params=parameters)

    assert calls[0]["params"] == parameters


def test_request_policy_per_call_retry_limit_does_not_mutate_default():
    responses = [Response(503), Response(200)]
    sleeps = []
    calls = []
    policy = RequestPolicy(
        max_retries=3,
        request_get=lambda **kwargs: calls.append(kwargs) or responses.pop(0),
        sleep=sleeps.append,
        allowed_hosts={"example.test"},
    )

    response = policy.get(
        "https://example.test",
        max_retries=0,
        raise_for_status=False,
    )

    assert response.status_code == 503
    assert len(calls) == 1
    assert sleeps == []
    assert policy.max_retries == 3


def test_request_policy_rejects_negative_per_call_retry_limit():
    policy = RequestPolicy(
        request_get=lambda **_kwargs: pytest.fail("must not request"),
        allowed_hosts={"example.test"},
    )

    with pytest.raises(ValueError, match="max_retries must not be negative"):
        policy.get("https://example.test", max_retries=-1)


def test_request_policy_wait_uses_injected_sleeper():
    sleeps = []
    policy = RequestPolicy(
        sleep=sleeps.append,
        allowed_hosts={"example.test"},
    )

    policy.wait(1.25)

    assert sleeps == [1.25]


def test_request_policy_rejects_negative_wait():
    policy = RequestPolicy(allowed_hosts={"example.test"})

    with pytest.raises(ValueError, match="delay must not be negative"):
        policy.wait(-0.1)


def test_request_policy_exception_retry_and_final_status_are_caller_controlled():
    outcomes = [requests.Timeout("slow"), Response(503)]
    sleeps = []

    def request_get(**_kwargs):
        value = outcomes.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    response = RequestPolicy(
        max_retries=1,
        request_get=request_get,
        sleep=sleeps.append,
        random_value=lambda: 1.0,
        allowed_hosts={"example.test"},
    ).get(
        "https://example.test",
        retry_exceptions=True,
        raise_for_status=False,
    )

    assert response.status_code == 503
    assert sleeps == [0.5]
    assert response.raise_calls == 0


def test_retry_after_never_returns_negative_delay():
    assert RequestPolicy.retry_delay(Response(429, {"Retry-After": "-3"}), 0) == 0


def test_retry_after_http_date_is_parsed_and_bounded():
    assert RequestPolicy.retry_delay(
        Response(429, {"Retry-After": "Wed, 21 Oct 2099 07:28:00 GMT"}), 0
    ) > 8


def test_retry_after_past_inline_budget_is_persisted_and_deferred():
    calls = []
    policy = RequestPolicy(
        max_retries=2,
        max_inline_wait=30,
        request_get=lambda **kwargs: calls.append(kwargs)
        or Response(429, {"Retry-After": "60"}),
        allowed_hosts={"example.test"},
    )

    with pytest.raises(HostRequestCooldownDeferred):
        policy.get("https://example.test")

    assert len(calls) == 1
    assert policy.retry_count == 1


def test_request_policy_uses_typed_profile_timeouts_by_default():
    calls = []
    RequestPolicy(
        max_retries=0,
        request_get=lambda **kwargs: calls.append(kwargs) or Response(),
        allowed_hosts={"example.test"},
        resource_profile="large",
    ).get("https://example.test")

    assert calls[0]["timeout"] == (30, 300)


def test_request_policy_rejects_unapproved_hosts_before_request():
    with pytest.raises(RequestSecurityError, match="host is not allowed"):
        RequestPolicy(
            request_get=lambda **_kwargs: pytest.fail("must not request"),
        ).get("https://127.0.0.1/private")


def test_request_policy_rejects_cross_host_redirect():
    response = Response(302, {"Location": "https://127.0.0.1/private"})
    with pytest.raises(RequestSecurityError, match="host is not allowed"):
        RequestPolicy(
            max_retries=0,
            request_get=lambda **_kwargs: response,
            allowed_hosts={"example.test"},
        ).get("https://example.test/start")


def test_request_policy_gates_every_actual_redirect_attempt():
    responses = [
        Response(302, {"Location": "https://example.test/final"}),
        Response(200),
    ]
    gate = RecordingGate()
    policy = RequestPolicy(
        max_retries=0,
        request_get=lambda **_kwargs: responses.pop(0),
        host_gate=gate,
        allowed_hosts={"example.test"},
    )

    assert policy.get("https://example.test/start").status_code == 200
    assert [key for key, _kwargs in gate.waits] == [
        "example.test",
        "example.test",
    ]
    assert policy.provider_attempts == 2
    assert policy.rate_wait_seconds == 0.5


def test_default_europe_pmc_start_interval_is_half_a_second():
    assert RequestPolicy()._host_interval("www.ebi.ac.uk") == 0.5


def test_request_policy_logs_no_api_key_or_query_value(caplog):
    responses = [Response(503), Response(200)]
    logger = logging.getLogger("tests.safe_request_policy")
    policy = RequestPolicy(
        max_retries=1,
        request_get=lambda **_kwargs: responses.pop(0),
        allowed_hosts={"example.test"},
        logger=logger,
        random_value=lambda: 0,
    )

    with caplog.at_level("DEBUG", logger=logger.name):
        policy.get(
            "https://example.test/data?api_key=secret-key",
            params={"query": "private-query"},
            raise_for_status=False,
        )

    assert "secret-key" not in caplog.text
    assert "private-query" not in caplog.text


def test_thematic_atlas_and_msc_share_ncbi_gate_across_processes(tmp_path):
    context = multiprocessing.get_context("fork")
    barrier = context.Barrier(2)
    output = context.Queue()
    processes = [
        context.Process(
            target=target,
            args=(str(tmp_path / "shared-gate"), barrier, output),
        )
        for target in (_take_thematic_atlas_ncbi_slot, _take_msc_ncbi_slot)
    ]

    for process in processes:
        process.start()
    timestamps = sorted(output.get(timeout=5) for _ in processes)
    for process in processes:
        process.join(timeout=5)
        assert process.exitcode == 0

    assert timestamps[1] - timestamps[0] >= 0.04


def test_request_policy_rejects_declared_oversized_response():
    response = Response(200, {"Content-Length": "65"})
    with pytest.raises(ResponseSizeLimitError, match="exceeds"):
        RequestPolicy(
            max_retries=0,
            request_get=lambda **_kwargs: response,
            allowed_hosts={"example.test"},
            resource_overrides={"max_xml_bytes": 64},
        ).get("https://example.test/data")


def test_request_policy_accepts_compressed_length_distinct_from_decoded_body():
    body = b"<article><body>decoded JATS</body></article>"
    response = StreamingResponse(
        body,
        {"Content-Length": "12", "Content-Encoding": "gzip"},
    )

    returned = RequestPolicy(
        max_retries=0,
        request_get=lambda **_kwargs: response,
        allowed_hosts={"example.test"},
        resource_overrides={"max_xml_bytes": 64},
    ).get("https://example.test/data")

    assert returned._content == body


@pytest.mark.parametrize('failure', ['status', 'header', 'size', 'body', 'cancel', 'cleanup'])
def test_streamed_response_closed_on_every_failure(failure):
    response = StreamingResponse(b'body', {})
    closed = []
    def close():
        closed.append(True)
        if failure == 'cleanup':
            raise RuntimeError('cleanup failed')
    response.close = close
    if failure in {'status', 'cleanup'}:
        def raise_status():
            raise requests.HTTPError('original failure')
        response.raise_for_status = raise_status
    if failure == 'header': response.headers['Content-Length'] = 'bad'
    if failure == 'size': response.headers['Content-Length'] = '65'
    if failure in {'body', 'cancel'}:
        def interrupted(**kwargs):
            raise (KeyboardInterrupt('cancelled') if failure == 'cancel' else requests.ConnectionError('interrupted'))
        response.iter_content = interrupted
    policy = RequestPolicy(max_retries=0, request_get=lambda **kw: response,
                           allowed_hosts={'example.test'}, resource_overrides={'max_xml_bytes': 64})
    expected = KeyboardInterrupt if failure == 'cancel' else requests.HTTPError if failure in {'status', 'cleanup'} else requests.ConnectionError if failure == 'body' else ResponseSizeLimitError
    with pytest.raises(expected): policy.get('https://example.test/data')
    assert closed == [True]


@pytest.mark.allow_subprocess
def test_repeated_http_errors_release_a_single_connection_pool(tmp_path):
    import subprocess
    import sys
    # A child bounds a possible pool deadlock, and permits only its own loopback
    # server rather than weakening the suite's external-network guard.
    script = '''
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
import requests
from ThematicAtlases.infrastructure import RequestPolicy
class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def do_GET(self):
        self.send_response(400)
        self.send_header('Content-Length', '8')
        self.end_headers()
        self.wfile.write(b'rejected')
    def log_message(self, *args): pass
server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
connect = socket.socket.connect
def local_connect(sock, address):
    assert address == ('127.0.0.1', server.server_port)
    return connect(sock, address)
socket.socket.connect = local_connect
Thread(target=server.serve_forever, daemon=True).start()
with requests.Session() as session:
    session.trust_env = False
    session.mount('http://', requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=1, pool_block=True))
    policy = RequestPolicy(request_get=session.get, max_retries=0, host_gate=Mock(wait=Mock(return_value=0)))
    url = f'http://127.0.0.1:{server.server_port}/'
    def validate(value): assert value == url
    policy._validate_url = validate
    for _ in range(5):
        try: policy.get(url)
        except requests.HTTPError: pass
        else: raise AssertionError('expected HTTP failure')
server.shutdown()
server.server_close()
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stderr


def test_successful_response_remains_owned_by_caller():
    response = StreamingResponse(b'body', {})
    closed = []
    response.close = lambda: closed.append(True)
    policy = RequestPolicy(max_retries=0, request_get=lambda **kw: response, allowed_hosts={'example.test'})
    assert policy.get('https://example.test/data') is response
    assert closed == []


def test_bioc_gate_holds_one_transfer_and_propagates_final_retry_after(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from ThematicAtlases.integrations.pmc_text import BIOC_URL

    started, release = threading.Event(), threading.Event()
    gate = HostRequestGate(directory=tmp_path)
    started_at = []
    def get(**kwargs):
        started_at.append(time.time())
        started.set()
        assert release.wait(3)
        response = requests.Response()
        response.status_code = 503
        response.headers["Retry-After"] = "180"
        response._content = b""
        response._content_consumed = True
        return response

    def fetch():
        policy = RequestPolicy(max_retries=0, request_get=get, host_gate=gate, max_inline_wait=0.1)
        return policy.get(BIOC_URL.format(pmcid="PMC12"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(fetch)
        assert started.wait(3)
        with pytest.raises(HostRequestCooldownDeferred):
            pool.submit(fetch).result(timeout=2)
        release.set()
        with pytest.raises(requests.HTTPError) as failed:
            first.result(timeout=2)
    assert failed.value.response._thematic_atlases_retry_at >= started_at[0] + 179
    with pytest.raises(HostRequestCooldownDeferred):
        fetch()
    assert len(started_at) == 1


@pytest.mark.parametrize("url,expected", [
    ("https://www.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi", "eutils.ncbi.nlm.nih.gov"),
    ("https://www.ebi.ac.uk/ena/portal/api/filereport", "www.ebi.ac.uk/ena"),
    ("https://www.ebi.ac.uk/biostudies/api/v1/studies", "www.ebi.ac.uk/biostudies"),
])
def test_final_retry_after_blocks_converter_service_lane(tmp_path, url, expected):
    from meta_standards_converter.helpers.request_helper import HostRequestGate, HostRequestCooldownDeferred
    gate = HostRequestGate(tmp_path / "gate")
    policy = RequestPolicy(host_gate=gate, max_retries=0,
                           request_get=lambda **kwargs: Response(429, {"Retry-After": "120"}))
    policy.get(url, raise_for_status=False)
    with pytest.raises(HostRequestCooldownDeferred):
        gate.wait(expected, min_interval_seconds=0, max_wait_seconds=0)


def test_converter_final_429_protects_discovery_even_when_not_retrying_429(tmp_path):
    gate = HostRequestGate(tmp_path/'gate')
    url = 'https://www.ebi.ac.uk/ena/portal/api/filereport'
    requester = RateLimitedRequester('ena', settings=RequestSettings(max_retries=0,retry_statuses=()),
                                     get=lambda *a,**k: Response(429,{'Retry-After':'120'}), host_gate=gate)
    assert requester.get(url,allow_redirects=False).status_code == 429
    atlas = RequestPolicy(host_gate=gate,max_inline_wait=2,request_get=lambda **kwargs: pytest.fail('cooldown bypass'))
    with pytest.raises(HostRequestCooldownDeferred):
        atlas.get(url)


def test_collection_transport_counts_discovery_and_standalone_repairs(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("MSC_COLLECTION_BATCH", "1")
    caplog.set_level(logging.DEBUG, logger="meta_standards_converter.operations")
    gate = RecordingGate()
    target = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
    policy = RequestPolicy(max_retries=0, request_get=lambda **kw: Response(200), host_gate=gate)
    policy.get(target)
    repair = RateLimitedRequester("ncbi_eutils", settings=RequestSettings(max_retries=0),
        get=lambda *args, **kw: Response(429, {"Retry-After":"4"}), host_gate=gate)
    repair.get(target)
    events = [r.msc_event for r in caplog.records if hasattr(r, "msc_event")]
    assert [e["event_type"] for e in events] == ["provider_request_started","provider_request_started","provider_rate_limited"]
    assert len({e["attributes"]["service_key"] for e in events}) == 1
