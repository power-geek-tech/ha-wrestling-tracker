"""Reading remote ICS and JSON feeds safely.

Only public ``https`` URLs without credentials are read. Every connection,
including after a redirect, goes through a resolver that drops loopback,
private, link-local, multicast, reserved and other non-global addresses, so
a feed URL cannot be used to reach the local network or cloud metadata
services, even through DNS rebinding. TLS certificates are verified. Bodies
are capped in bytes, requests in time, redirects in number. No cookies are
kept. Feed URLs can carry private tokens, so they are never logged or shown:
``redact_url`` keeps only the scheme and host.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import ipaddress
import socket
import ssl
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from .const import (
    FEED_MAX_BYTES,
    FEED_MAX_REDIRECTS,
    FEED_TIMEOUT_SECONDS,
    MAX_URL_LENGTH,
    REMOTE_MAX_RETRY_AFTER,
)

USER_AGENT = "HomeAssistant-WrestlingTracker"
_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa", ".lan", ".intranet")


class FetchError(Exception):
    """A feed could not be read. ``reason`` is a stable code, never the URL."""

    def __init__(self, reason: str, *, status: int | None = None, retry_after: float = 0) -> None:
        """Init with the reason code."""
        super().__init__(reason if status is None else f"{reason} (HTTP {status})")
        self.reason = reason
        self.status = status
        self.retry_after = retry_after


@dataclass(slots=True)
class FetchResult:
    """A successful read: a body, or ``not_modified``."""

    body: bytes | None
    etag: str | None
    last_modified: str | None

    @property
    def not_modified(self) -> bool:
        """The server answered 304: the last good snapshot is current."""
        return self.body is None


def redact_url(url: str | None) -> str | None:
    """Scheme and host only, safe for status, logs and diagnostics."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return "invalid URL"
    return f"{parts.scheme}://{parts.hostname}/…" if parts.hostname else "invalid URL"


def is_public_address(address: str) -> bool:
    """Whether an IP address is globally routable (not local, private, etc.)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def validate_url(url: Any) -> str:
    """A feed URL allowed by the policy; raises FetchError('invalid_url')."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise FetchError("invalid_url")
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as err:
        raise FetchError("invalid_url") from err
    host = (parts.hostname or "").rstrip(".").casefold()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise FetchError("invalid_url")
    if port not in (None, 443):
        raise FetchError("invalid_url")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
        raise FetchError("forbidden_address")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        if not is_public_address(host.strip("[]")):
            raise FetchError("forbidden_address")
    return url.strip()


class PublicResolver(AbstractResolver):
    """Resolves host names and keeps only public addresses."""

    def __init__(self, inner: AbstractResolver | None = None) -> None:
        """Wrap a resolver (the threaded system resolver by default)."""
        self._inner = inner or aiohttp.ThreadedResolver()

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        """Resolve, then drop every non-public address."""
        results = await self._inner.resolve(host, port, family)
        public = [result for result in results if is_public_address(result["host"])]
        if not public:
            raise OSError(f"{host} has no public address")
        return public

    async def close(self) -> None:
        """Close the wrapped resolver."""
        await self._inner.close()


def _retry_after(value: str | None, now: datetime) -> float:
    """Seconds from a Retry-After header, capped; 0 when absent or invalid."""
    if not value:
        return 0
    value = value.strip()
    seconds: float
    if value.isdigit():
        seconds = float(value)
    else:
        try:
            when = parsedate_to_datetime(value)
        except TypeError, ValueError:
            return 0
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - now).total_seconds()
    return max(0.0, min(seconds, REMOTE_MAX_RETRY_AFTER.total_seconds()))


class FeedFetcher:
    """Reads feeds through a dedicated session using the public-only resolver."""

    def __init__(
        self,
        ssl_context: ssl.SSLContext | None = None,
        *,
        session_factory: Callable[[], Any] | None = None,
        max_bytes: int = FEED_MAX_BYTES,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``session_factory`` replaces the real session in tests."""
        self._ssl = ssl_context
        self._factory = session_factory
        self._session: Any = None
        self._max_bytes = max_bytes
        self._now = now

    def _get_session(self) -> Any:
        if self._session is None:
            if self._factory is not None:
                self._session = self._factory()
            else:
                connector = aiohttp.TCPConnector(
                    resolver=PublicResolver(),
                    ssl=self._ssl if self._ssl is not None else True,
                    limit=2,
                )
                self._session = aiohttp.ClientSession(
                    connector=connector,
                    cookie_jar=aiohttp.DummyCookieJar(),
                    timeout=aiohttp.ClientTimeout(total=FEED_TIMEOUT_SECONDS),
                )
        return self._session

    async def async_close(self) -> None:
        """Close the session (entry unload)."""
        if self._session is not None and self._factory is None:
            await self._session.close()
        self._session = None

    async def async_fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        accept: str = "*/*",
    ) -> FetchResult:
        """GET a feed with conditional headers. Raises FetchError."""
        current = validate_url(url)
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        session = self._get_session()
        for _ in range(FEED_MAX_REDIRECTS + 1):
            try:
                async with session.get(
                    current,
                    headers=headers,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=FEED_TIMEOUT_SECONDS),
                ) as response:
                    status = response.status
                    if status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise FetchError("http", status=status)
                        current = validate_url(urljoin(current, location))
                        continue
                    if status == 304:
                        return FetchResult(None, etag, last_modified)
                    if status in (429, 503):
                        raise FetchError(
                            "rate_limited",
                            status=status,
                            retry_after=_retry_after(
                                response.headers.get("Retry-After"), self._now()
                            ),
                        )
                    if status >= 400 or status < 200:
                        raise FetchError("http", status=status)
                    length = response.headers.get("Content-Length")
                    if length and length.isdigit() and int(length) > self._max_bytes:
                        raise FetchError("too_large")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > self._max_bytes:
                            raise FetchError("too_large")
                    return FetchResult(
                        bytes(body),
                        response.headers.get("ETag"),
                        response.headers.get("Last-Modified"),
                    )
            except FetchError:
                raise
            except TimeoutError as err:
                raise FetchError("timeout") from err
            except aiohttp.ClientSSLError as err:
                raise FetchError("tls") from err
            except (aiohttp.ClientError, OSError) as err:
                raise FetchError("unreachable") from err
        raise FetchError("too_many_redirects")
