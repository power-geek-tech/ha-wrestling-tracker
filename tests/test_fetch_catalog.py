"""Remote feed safety (SSRF, limits, conditional requests) and the community catalog."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import socket
from typing import Any

import pytest

from custom_components.wrestling_events.catalog import (
    CATALOG_FILE,
    CatalogError,
    load_catalog,
    validate_catalog,
)
from custom_components.wrestling_events.fetch import (
    FeedFetcher,
    FetchError,
    PublicResolver,
    is_public_address,
    redact_url,
    validate_url,
)
from custom_components.wrestling_events.promotions import BY_KEY

RESERVED = set(BY_KEY) | {"all"}


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/feed.ics",
        "http://example.com/feed.ics",
        "https://user:secret@example.com/feed.ics",
        "https://example.com:8443/feed.ics",
        "https://localhost/feed",
        "https://printer.local/feed",
        "https://nas/feed",
        "https://127.0.0.1/feed",
        "https://10.0.0.5/feed",
        "https://192.168.1.2/feed",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/feed",
        "https://[fd00::1]/feed",
        "https://[::ffff:127.0.0.1]/feed",
        "https://224.0.0.1/feed",
        "javascript:alert(1)",
        "",
        None,
        "https://" + "a" * 2050 + ".com/",
    ],
)
def test_forbidden_urls_are_rejected(url: Any) -> None:
    """SAFE-01."""
    with pytest.raises(FetchError) as err:
        validate_url(url)
    assert err.value.reason in ("invalid_url", "forbidden_address")
    assert "secret" not in str(err.value)


def test_public_url_is_allowed_and_redacted() -> None:
    """SAFE-03: only scheme and host are ever shown."""
    url = "https://calendar.example.com/private/abc123.ics?token=s3cret"
    assert validate_url(url) == url
    assert redact_url(url) == "https://calendar.example.com/…"
    assert redact_url(None) is None
    assert is_public_address("8.8.8.8") and not is_public_address("100.64.0.1")


class _FakeResolver:
    def __init__(self, hosts: list[str]) -> None:
        self.hosts = hosts

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET):
        return [
            {"hostname": host, "host": ip, "port": port, "family": family, "proto": 0, "flags": 0}
            for ip in self.hosts
        ]

    async def close(self) -> None:
        return None


async def test_resolver_drops_private_addresses() -> None:
    """DNS rebinding: a public name that resolves to a private address is refused."""
    resolver = PublicResolver(_FakeResolver(["10.0.0.1", "93.184.216.34"]))
    results = await resolver.resolve("example.com", 443)
    assert [r["host"] for r in results] == ["93.184.216.34"]
    with pytest.raises(OSError):
        await PublicResolver(_FakeResolver(["127.0.0.1", "169.254.169.254"])).resolve("evil.test")


class _Content:
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def iter_chunked(self, size: int):
        for index in range(0, len(self.body), size):
            yield self.body[index : index + size]


class _Response:
    def __init__(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.content = _Content(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Session:
    """Answers queued responses and records requests."""

    def __init__(self, *responses: _Response) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.requests.append((url, kwargs["headers"]))
        assert kwargs["allow_redirects"] is False
        return self.responses.pop(0)


def _fetcher(session: _Session, **kwargs: Any) -> FeedFetcher:
    return FeedFetcher(
        session_factory=lambda: session,
        now=lambda: datetime(2027, 1, 1, tzinfo=UTC),
        **kwargs,
    )


async def test_fetch_conditional_and_redirects() -> None:
    """JOB-05: ETag/Last-Modified are sent and a 304 keeps the snapshot."""
    session = _Session(
        _Response(301, headers={"Location": "/moved.json"}),
        _Response(200, b"{}", {"ETag": '"v2"', "Last-Modified": "Fri, 01 Jan 2027 00:00:00 GMT"}),
        _Response(304),
    )
    fetcher = _fetcher(session)
    result = await fetcher.async_fetch("https://feeds.example.com/feed.json")
    assert result.body == b"{}" and result.etag == '"v2"'
    assert session.requests[1][0] == "https://feeds.example.com/moved.json"
    again = await fetcher.async_fetch(
        "https://feeds.example.com/feed.json", etag='"v2"', last_modified=result.last_modified
    )
    assert again.not_modified
    assert session.requests[2][1]["If-None-Match"] == '"v2"'
    assert "Cookie" not in session.requests[2][1]


async def test_redirect_to_a_forbidden_address_is_refused() -> None:
    """SAFE-01: redirects are checked again."""
    session = _Session(_Response(302, headers={"Location": "https://169.254.169.254/latest"}))
    with pytest.raises(FetchError) as err:
        await _fetcher(session).async_fetch("https://feeds.example.com/feed.json")
    assert err.value.reason == "forbidden_address"
    session = _Session(*[_Response(302, headers={"Location": "/again"}) for _ in range(4)])
    with pytest.raises(FetchError) as err:
        await _fetcher(session).async_fetch("https://feeds.example.com/feed.json")
    assert err.value.reason == "too_many_redirects"
    assert len(session.requests) == 4


async def test_size_limits_and_rate_limits() -> None:
    """Bounded bodies; Retry-After is honored and capped."""
    with pytest.raises(FetchError, match="too_large"):
        await _fetcher(_Session(_Response(200, headers={"Content-Length": "5000000"}))).async_fetch(
            "https://feeds.example.com/f"
        )
    with pytest.raises(FetchError, match="too_large"):
        await _fetcher(_Session(_Response(200, b"x" * 300)), max_bytes=100).async_fetch(
            "https://feeds.example.com/f"
        )
    with pytest.raises(FetchError) as err:
        await _fetcher(_Session(_Response(429, headers={"Retry-After": "120"}))).async_fetch(
            "https://feeds.example.com/f"
        )
    assert err.value.reason == "rate_limited" and err.value.retry_after == 120
    with pytest.raises(FetchError) as err:
        await _fetcher(
            _Session(_Response(503, headers={"Retry-After": "Sat, 01 Jan 2028 00:00:00 GMT"}))
        ).async_fetch("https://feeds.example.com/f")
    assert err.value.retry_after == 24 * 3600
    with pytest.raises(FetchError) as err:
        await _fetcher(_Session(_Response(404))).async_fetch("https://feeds.example.com/f?t=tok")
    assert err.value.reason == "http" and "tok" not in str(err.value)


def test_real_session_verifies_tls_and_uses_the_public_resolver() -> None:
    """The production session is built with TLS verification and the safe resolver."""
    import asyncio

    async def build() -> None:
        fetcher = FeedFetcher()
        session = fetcher._get_session()
        connector = session.connector
        assert isinstance(connector._resolver, PublicResolver)
        assert connector._ssl is not False
        await fetcher.async_close()

    asyncio.run(build())


# --- catalog -------------------------------------------------------------------


def test_bundled_catalog_has_the_six_requested_promotions() -> None:
    """CAT-01: exact identities, regions and honest (manual-only) modes."""
    catalog = load_catalog(RESERVED)
    assert {p.key: p.display_name for p in catalog} == {
        "c4_ca": "C*4 Wrestling",
        "acclaim_ca": "Acclaim Pro Wrestling",
        "mystery_wrestling_ca": "Mystery Wrestling",
        "remix_ca": "Remix Wrestling",
        "premier_canadian_ca": "Premier Canadian Wrestling",
        "gatineau_pro_ca": "Gatineau Pro Wrestling",
    }
    by_key = {p.key: p for p in catalog}
    assert "Premiere Canadian Wrestling" in by_key["premier_canadian_ca"].aliases
    assert "Capital City Championship Combat" in by_key["c4_ca"].aliases
    assert by_key["mystery_wrestling_ca"].region == "Gatineau, Quebec"
    for item in catalog:
        assert item.country_code == "CA"
        assert item.default_timezone == "America/Toronto"
        assert "manual" in item.source_modes and "thesportsdb" not in item.source_modes
        assert item.evidence_urls
    raw = json.loads(CATALOG_FILE.read_text())
    assert all(p["automated_source"] is None for p in raw["promotions"])


def _catalog(**change: Any) -> dict[str, Any]:
    raw = json.loads(CATALOG_FILE.read_text())
    raw["promotions"][0].update(change)
    return raw


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({**json.loads(CATALOG_FILE.read_text()), "catalog_version": 2}, "catalog_version"),
        (_catalog(key="wwe"), "reserved"),
        (_catalog(key="all"), "reserved"),
        (_catalog(key="acclaim_ca"), "duplicate key"),
        (_catalog(display_name="Acclaim Pro Wrestling"), "ambiguous"),
        (_catalog(default_timezone="Ottawa"), "default_timezone"),
        (_catalog(source_modes=["scraper"]), "source_modes"),
        (_catalog(automated_source={"type": "eventbrite"}), "automated_source"),
        (_catalog(website_url="http://example.com"), "website_url"),
        (_catalog(display_name="<b>C4</b>"), "markup"),
        (_catalog(extra_field=1), "unknown fields"),
        (_catalog(evidence_urls=[]), "evidence_urls"),
    ],
)
def test_invalid_catalogs_are_rejected(data: dict[str, Any], message: str) -> None:
    """CAT-02 / contribution validation."""
    with pytest.raises(CatalogError, match=message):
        validate_catalog(data, RESERVED)


def test_an_invalid_catalog_file_is_ignored(tmp_path) -> None:
    """CAT-02: an unusable catalog is empty, never an error at setup."""
    path = tmp_path / "catalog.json"
    path.write_text("{not json")
    assert load_catalog(RESERVED, path) == []


def test_the_validator_script_runs_without_home_assistant(tmp_path) -> None:
    """scripts/validate.py: stdlib only, same rules, meaningful exit codes."""
    import subprocess
    import sys

    root = Path(__file__).parent.parent
    script = str(root / "scripts" / "validate.py")

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        # -I: isolated mode, so nothing from the current directory or the venv's
        # Home Assistant is needed by the checker's own imports.
        return subprocess.run(
            [sys.executable, "-I", script, *args], capture_output=True, text=True, check=False
        )

    result = run("catalog")
    assert result.returncode == 0 and "OK: 6 promotions" in result.stdout
    fixture = root / "tests" / "fixtures" / "independent" / "community-feed-synthetic.json"
    assert run("feed", str(fixture)).returncode == 0
    bad = json.loads(fixture.read_text())
    bad["events"][0]["name"] = "<b>x</b>"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    result = run("feed", str(path))
    assert result.returncode == 1 and "skipped" in result.stdout
    bad_catalog = tmp_path / "catalog.json"
    bad_catalog.write_text(json.dumps(_catalog(automated_source={"type": "x"})))
    assert run("catalog", str(bad_catalog)).returncode == 1
    assert run().returncode == 2
