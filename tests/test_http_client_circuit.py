"""The shared HTTP client: total time limit, retries and the per-host circuit breaker [REH]."""

import asyncio
import time

import httpx
import pytest

from bot import http_client
from bot.http_client import CircuitBreaker, RequestConfig, SharedHttpClient

URL = "https://x.com/status/1"


class _Upstream:
    """Stands in for httpx: gives out the prepared answers, then repeats the last one."""

    def __init__(self, *answers: "httpx.Response | Exception | float") -> None:
        self.answers = list(answers)
        self.calls = 0

    async def request(self, *, method: str, url: str, **_kwargs) -> httpx.Response:
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        if isinstance(answer, float):  # an answer that takes this long
            await asyncio.sleep(answer)
            answer = httpx.Response(200)
        if isinstance(answer, Exception):
            raise answer
        answer.request = httpx.Request(method, url)
        return answer


def _client(*answers: "httpx.Response | Exception | float") -> tuple[SharedHttpClient, _Upstream]:
    client, upstream = SharedHttpClient({}), _Upstream(*answers)
    client.client = upstream  # type: ignore[assignment]
    return client, upstream


def _quick(**changes) -> RequestConfig:
    return RequestConfig(**{"connect_timeout": 0.01, "retry_delay_base": 0.001, "retry_delay_max": 0.001, **changes})


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(http_client.time, "monotonic", lambda: now[0])
    return now


async def test_retries_abort_when_breaker_opens() -> None:
    client, upstream = _client(httpx.ConnectError("connection refused"))
    breaker = client._get_circuit_breaker("x.com")
    for _ in range(breaker.failure_threshold - 1):  # one more failure opens it
        breaker.record_failure()

    with pytest.raises(httpx.ConnectError):
        await client.request("GET", URL, _quick(max_retries=3))

    assert upstream.calls == 1
    assert breaker.state == "OPEN"
    assert client.metrics.circuit_breaker_trips == 1
    assert client.metrics.requests_retried == 0


async def test_an_open_breaker_refuses_without_asking_the_host() -> None:
    client, upstream = _client(httpx.Response(200))
    breaker = client._get_circuit_breaker("x.com")
    for _ in range(breaker.failure_threshold):
        breaker.record_failure()

    with pytest.raises(httpx.RequestError, match="Circuit breaker OPEN"):
        await client.request("GET", URL, _quick())
    assert upstream.calls == 0


def test_failures_far_apart_do_not_open_the_breaker(clock: list[float]) -> None:
    """Five bad moments in a week of good answers used to block a healthy host."""
    breaker = CircuitBreaker(failure_threshold=5, window=60.0)
    for _ in range(50):
        breaker.record_failure()
        clock[0] += 20
    assert breaker.can_request()


def test_failures_close_together_open_it_until_the_rest_is_over(clock: list[float]) -> None:
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=15.0, window=60.0)
    for _ in range(3):
        assert breaker.can_request()
        breaker.record_failure()
    assert not breaker.can_request()

    clock[0] += 16  # the host may show whether it is back
    assert breaker.can_request()
    breaker.record_failure()
    assert not breaker.can_request(), "one failed trial is enough"

    clock[0] += 16
    assert breaker.can_request()
    breaker.record_success()
    breaker.record_failure()
    assert breaker.can_request(), "a good trial starts the count again"


async def test_total_timeout_ends_an_answer_that_never_finishes() -> None:
    client, _ = _client(30.0)
    started = time.monotonic()
    with pytest.raises(httpx.TimeoutException, match=r"x\.com"):
        await client.request("GET", URL, _quick(total_timeout=0.05))
    assert time.monotonic() - started < 5


async def test_retries_stay_inside_the_total_timeout() -> None:
    """Attempts and waits together, not each of them, get the time."""
    client, upstream = _client(httpx.ConnectError("refused"))
    started = time.monotonic()
    with pytest.raises(httpx.ConnectError, match="refused"):  # the real reason, not "out of time"
        await client.request("GET", URL, _quick(max_retries=50, retry_delay_base=0.05, retry_delay_max=0.05, total_timeout=0.2))
    assert time.monotonic() - started < 0.2
    assert 1 < upstream.calls < 5


async def test_a_server_error_is_tried_again_and_a_client_error_is_an_answer() -> None:
    client, upstream = _client(httpx.Response(503), httpx.Response(404))
    response = await client.request("GET", URL, _quick(max_retries=2))
    assert response.status_code == 404
    assert upstream.calls == 2
    assert client.metrics.requests_retried == 1


async def test_a_server_that_only_fails_raises_its_status() -> None:
    client, upstream = _client(httpx.Response(503))
    with pytest.raises(httpx.HTTPStatusError, match="503"):
        await client.request("GET", URL, _quick(max_retries=2))
    assert upstream.calls == 3


async def test_waiting_requests_are_let_through_after_a_timeout() -> None:
    """A cancelled request must give its place at the host back."""
    client, _ = _client(30.0, httpx.Response(200))
    client.set_host_limits("x.com", http_client.HostLimits(max_concurrent=1))
    with pytest.raises(httpx.TimeoutException):
        await client.request("GET", URL, _quick(total_timeout=0.05))
    assert (await client.request("GET", URL, _quick())).status_code == 200


def test_settings_from_the_environment_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"HTTP2_ENABLE": "false", "HTTP_MAX_CONNECTIONS": "7", "HTTP_TOTAL_DEADLINE_MS": "2500"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(http_client, "_http_client_instance", None)

    async def made() -> SharedHttpClient:
        client = await http_client.get_http_client()
        await http_client.cleanup_http_client()
        return client

    client = asyncio.run(made())
    assert (client.http2_enabled, client.max_connections, client.default_config.total_timeout) == (False, 7, 2.5)


def test_a_typo_in_a_setting_falls_back_to_the_default() -> None:
    client = SharedHttpClient({"HTTP_MAX_CONNECTIONS": "many", "HTTP_READ_TIMEOUT_MS": "-1"})
    assert (client.max_connections, client.default_config.read_timeout) == (64, 5.0)
