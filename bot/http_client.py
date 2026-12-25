"""Shared async HTTP/2 client. [PA][RM].

One client for the whole bot, so connections stay open between requests:
- HTTP/2 when the ``h2`` package is there
- A limit on concurrent requests per host, to avoid WAF throttling
- Retries with backoff and jitter, all inside one total time limit
- A circuit breaker per host

Settings: HTTP2_ENABLE, HTTP_MAX_CONNECTIONS, HTTP_MAX_KEEPALIVE_CONNECTIONS,
HTTP_CONNECT_TIMEOUT_MS, HTTP_READ_TIMEOUT_MS, HTTP_TOTAL_DEADLINE_MS.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx
from httpx import AsyncClient, HTTPStatusError, RequestError, Response

from .utils.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = get_logger(__name__)


@dataclass
class RequestConfig:
    """Configuration for individual HTTP requests. [CMV]."""

    connect_timeout: float = 1.5  # seconds
    read_timeout: float = 5.0  # seconds, for each piece of the answer
    total_timeout: float = 6.0  # seconds, for everything: attempts, waits and the whole answer
    max_retries: int = 3
    retry_delay_base: float = 1.0  # seconds
    retry_delay_max: float = 8.0  # seconds
    retry_exponential_base: float = 1.5
    follow_redirects: bool = True
    max_redirects: int = 5


@dataclass
class HostLimits:
    """Per-host concurrency and circuit breaker limits. [REH]."""

    max_concurrent: int = 4
    circuit_breaker_failures: int = 5
    circuit_breaker_window: float = 60.0  # seconds
    circuit_breaker_cooldown: float = 15.0  # seconds


@dataclass
class ClientMetrics:
    """HTTP client metrics for monitoring. [PA]."""

    requests_total: int = 0
    requests_success: int = 0
    requests_failed: int = 0
    requests_retried: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    circuit_breaker_trips: int = 0
    total_bytes_downloaded: int = 0
    avg_response_time_ms: float = 0.0


class CircuitBreaker:
    """Gives a host a rest after ``failure_threshold`` failures within ``window`` seconds. [REH].

    Failures further apart say nothing about now: counted over the life of the process,
    five in a week of good answers blocked a healthy host.
    """

    def __init__(self, failure_threshold: int = 5, recovery_timeout: float = 15.0, window: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.window = window
        self.failures: deque[float] = deque(maxlen=failure_threshold)  # when the latest ones happened
        self.state = "CLOSED"  # CLOSED, OPEN, HALF_OPEN

    def can_request(self) -> bool:
        """Check if requests are allowed through the circuit breaker."""
        if self.state == "OPEN" and time.monotonic() - self.failures[-1] > self.recovery_timeout:
            self.state = "HALF_OPEN"
        return self.state != "OPEN"

    def record_success(self) -> None:
        """Record a successful request."""
        if self.state == "HALF_OPEN":
            self.state = "CLOSED"
            self.failures.clear()

    def record_failure(self) -> None:
        """Record a failed request."""
        now = time.monotonic()
        self.failures.append(now)
        too_many = len(self.failures) == self.failure_threshold and now - self.failures[0] <= self.window
        if self.state == "HALF_OPEN" or too_many:
            self.state = "OPEN"


def _positive(config: Mapping[str, Any], name: str, default: float) -> float:
    """A setting as a number. A typo in it must not stop every request. [IV]"""
    try:
        value = float(config.get(name, default))
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        return value
    logger.warning(f"{name} is not a number above 0; using {default:g}")
    return default


class SharedHttpClient:
    """Shared async HTTP client with optimizations. [PA][RM]."""

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Initialize shared HTTP client with configuration."""
        self.config = config or {}
        self.client: AsyncClient | None = None
        self.metrics = ClientMetrics()

        # Per-host state tracking
        self.host_semaphores: dict[str, asyncio.Semaphore] = {}
        self.host_circuit_breakers: dict[str, CircuitBreaker] = {}
        self.host_limits: dict[str, HostLimits] = {}

        # Default request configuration
        self.default_config = RequestConfig(
            connect_timeout=_positive(self.config, "HTTP_CONNECT_TIMEOUT_MS", 1500) / 1000,
            read_timeout=_positive(self.config, "HTTP_READ_TIMEOUT_MS", 5000) / 1000,
            total_timeout=_positive(self.config, "HTTP_TOTAL_DEADLINE_MS", 6000) / 1000,
        )

        # HTTP client configuration
        self.http2_enabled = str(self.config.get("HTTP2_ENABLE", True)).strip().lower() in {"1", "true", "yes", "on"}
        self.max_connections = int(_positive(self.config, "HTTP_MAX_CONNECTIONS", 64))
        self.max_keepalive = int(_positive(self.config, "HTTP_MAX_KEEPALIVE_CONNECTIONS", 32))

        logger.info(f"🌐 SharedHttpClient initialized (HTTP/2: {self.http2_enabled})")

    async def __aenter__(self):
        """Async context manager entry."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.stop()

    async def start(self) -> None:
        """Start the HTTP client with optimized configuration."""
        if self.client is not None:
            return  # Already started

        # Configure HTTP client with optimizations
        # Gracefully disable HTTP/2 if the optional 'h2' dependency is missing [REH]
        if self.http2_enabled:
            try:
                import h2  # type: ignore  # noqa: F401
            except ImportError:
                self.http2_enabled = False
                logger.info("🌐 HTTP/2 not available (h2 missing); falling back to HTTP/1.1")

        limits = httpx.Limits(
            max_connections=self.max_connections,
            max_keepalive_connections=self.max_keepalive,
            keepalive_expiry=30.0,  # Keep connections alive for 30s
        )

        timeout = httpx.Timeout(
            connect=self.default_config.connect_timeout,
            read=self.default_config.read_timeout,
            write=5.0,
            pool=1.0,
        )

        headers = {
            "User-Agent": "Discord-LLM-Bot/1.0 (+https://github.com/example/discord-llm-chatbot)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Accept-Encoding": "gzip, deflate, br",
            "DNT": "1",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }

        self.client = AsyncClient(
            limits=limits,
            timeout=timeout,
            headers=headers,
            http2=self.http2_enabled,
            follow_redirects=True,
            max_redirects=5,
        )

        logger.info("✅ SharedHttpClient started with optimized configuration")

    async def stop(self) -> None:
        """Stop the HTTP client and clean up resources."""
        if self.client is not None:
            await self.client.aclose()
            self.client = None
            logger.info("🛑 SharedHttpClient stopped")

    def _get_host_semaphore(self, host: str) -> asyncio.Semaphore:
        """Get or create per-host concurrency semaphore. [RM]."""
        if host not in self.host_semaphores:
            limits = self.host_limits.get(host, HostLimits())
            self.host_semaphores[host] = asyncio.Semaphore(limits.max_concurrent)
        return self.host_semaphores[host]

    def _get_circuit_breaker(self, host: str) -> CircuitBreaker:
        """Get or create per-host circuit breaker. [REH]."""
        if host not in self.host_circuit_breakers:
            limits = self.host_limits.get(host, HostLimits())
            self.host_circuit_breakers[host] = CircuitBreaker(limits.circuit_breaker_failures, limits.circuit_breaker_cooldown, limits.circuit_breaker_window)
        return self.host_circuit_breakers[host]

    async def request(self, method: str, url: str, config: RequestConfig | None = None, **kwargs) -> Response:
        """Send a request; connection errors, timeouts and 5xx answers are tried again. [REH][PA].

        Raises httpx.RequestError or httpx.HTTPStatusError when nothing worked within
        ``config.total_timeout``.
        """
        config = config or self.default_config
        host = urlparse(url).netloc.lower()
        breaker = self._get_circuit_breaker(host)
        if not breaker.can_request():
            self.metrics.circuit_breaker_trips += 1
            msg = f"Circuit breaker OPEN for {host}"
            raise httpx.RequestError(msg)
        try:
            # The read timeout never ends a server that keeps sending a little. This does.
            async with asyncio.timeout(config.total_timeout):
                return await self._attempts(method, url, host, config, breaker, **kwargs)
        except TimeoutError as e:
            breaker.record_failure()
            self.metrics.requests_failed += 1
            msg = f"no complete answer from {host} in {config.total_timeout:g} s"
            logger.error(f"❌ HTTP request failed: {msg}")
            raise httpx.ReadTimeout(msg) from e

    async def _attempts(self, method: str, url: str, host: str, config: RequestConfig, breaker: CircuitBreaker, **kwargs) -> Response:
        """Try until an answer comes, or until another attempt no longer fits in the time."""
        deadline = time.monotonic() + config.total_timeout
        semaphore = self._get_host_semaphore(host)
        attempt = 0
        while True:
            attempt += 1
            try:
                async with semaphore:  # Limit per-host concurrency
                    return await self._send(method, url, config, breaker, **kwargs)
            except (RequestError, HTTPStatusError) as e:
                error = e
            breaker.record_failure()
            self.metrics.requests_failed += 1
            # httpx timeouts have no text of their own, so name the kind and the host.
            reason = f"{host} {type(error).__name__} {error}".strip()

            # The breaker can open during this request when earlier failures already
            # filled it. Do not sleep and burn more attempts on a host that is known
            # down. [PA][REH]
            if not breaker.can_request():
                self.metrics.circuit_breaker_trips += 1
                logger.warning(f"🔴 Circuit breaker OPEN for {host}: {breaker.failure_threshold} failures within {breaker.window:g} s")
                break
            delay = min(config.retry_delay_base * config.retry_exponential_base ** (attempt - 1), config.retry_delay_max)
            delay *= random.uniform(1.1, 1.3)  # nosec B311 - against thundering herds
            if attempt > config.max_retries or time.monotonic() + delay + config.connect_timeout > deadline:
                break
            logger.debug(
                f"🔄 HTTP request failed (attempt {attempt}/{config.max_retries + 1}), retrying in {delay:.1f}s: {reason}",
                extra={"event": "http.retry", "detail": {"url": url, "attempt": attempt, "delay_s": delay, "error": reason}},
            )
            self.metrics.requests_retried += 1
            await asyncio.sleep(delay)

        logger.error(f"❌ HTTP request failed after {attempt} attempts: {reason}")
        raise error

    async def _send(self, method: str, url: str, config: RequestConfig, breaker: CircuitBreaker, **kwargs) -> Response:
        """One attempt. A 4xx answer is an answer; a 5xx raises HTTPStatusError."""
        if self.client is None:
            await self.start()
        started = time.monotonic()
        timeout = httpx.Timeout(connect=config.connect_timeout, read=config.read_timeout, write=5.0, pool=1.0)
        response = await self.client.request(method=method, url=url, timeout=timeout, **kwargs)
        self.metrics.requests_total += 1
        if response.status_code >= 500:
            msg = f"HTTP {response.status_code}"
            raise HTTPStatusError(msg, request=response.request, response=response)
        breaker.record_success()
        self.metrics.requests_success += 1
        if response.status_code < 400:
            self.metrics.total_bytes_downloaded += len(response.content)
            took_ms = (time.monotonic() - started) * 1000
            self.metrics.avg_response_time_ms += (took_ms - self.metrics.avg_response_time_ms) / self.metrics.requests_success
        return response

    async def get(self, url: str, config: RequestConfig | None = None, **kwargs) -> Response:
        """Make GET request."""
        return await self.request("GET", url, config, **kwargs)

    async def post(self, url: str, config: RequestConfig | None = None, **kwargs) -> Response:
        """Make POST request."""
        return await self.request("POST", url, config, **kwargs)

    async def head(self, url: str, config: RequestConfig | None = None, **kwargs) -> Response:
        """Make HEAD request."""
        return await self.request("HEAD", url, config, **kwargs)

    def get_metrics(self) -> ClientMetrics:
        """Get current HTTP client metrics."""
        return self.metrics

    def set_host_limits(self, host: str, limits: HostLimits) -> None:
        """Configure per-host limits. [CMV]."""
        self.host_limits[host] = limits
        logger.info(f"🔧 Set limits for {host}: max_concurrent={limits.max_concurrent}")


# Global singleton instance
_http_client_instance: SharedHttpClient | None = None


async def get_http_client(config: Mapping[str, Any] | None = None) -> SharedHttpClient:
    """Get or create the shared HTTP client instance, with the HTTP_* settings of the environment. [CA]."""
    global _http_client_instance

    if _http_client_instance is None:
        _http_client_instance = SharedHttpClient(os.environ if config is None else config)
        await _http_client_instance.start()

    return _http_client_instance


async def cleanup_http_client() -> None:
    """Clean up the shared HTTP client instance."""
    global _http_client_instance

    # Let go of it first: a request that comes in while it closes then gets a new one. [REH]
    client, _http_client_instance = _http_client_instance, None
    if client is not None:
        await client.stop()


def configure_host_limits(host: str, limits: HostLimits) -> None:
    """Configure limits for a specific host. [CMV]."""
    if _http_client_instance is not None:
        _http_client_instance.set_host_limits(host, limits)
