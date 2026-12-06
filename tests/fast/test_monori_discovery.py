"""Offline exact issuer and trusted collection metadata contracts."""

import pytest

from ci.quality.monori_discovery import DISCOVERY_URL, ENDPOINTS, valid_discovery


def metadata() -> dict[str, object]:
    """Return synthetic trusted collector metadata."""
    return {
        "url": DISCOVERY_URL,
        "status": 200,
        "tls_verified": True,
        "redirects_followed": False,
        "content_type": "application/json; charset=utf-8",
    }


def test_exact_contract() -> None:
    assert valid_discovery(ENDPOINTS.copy(), metadata())


@pytest.mark.parametrize("key", tuple(ENDPOINTS))
@pytest.mark.parametrize("suffix", ["?next=login", "#fragment", "extra", " "])
def test_endpoint_drift(key: str, suffix: str) -> None:
    document = ENDPOINTS.copy()
    document[key] += suffix
    assert not valid_discovery(document, metadata())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("url", "https://example.invalid/discovery"),
        ("status", 302),
        ("status", "200"),
        ("tls_verified", False),
        ("tls_verified", 1),
        ("redirects_followed", True),
        ("content_type", "text/html"),
    ],
)
def test_untrusted_metadata(key: str, value: object) -> None:
    evidence = metadata()
    evidence[key] = value
    assert not valid_discovery(ENDPOINTS.copy(), evidence)


@pytest.mark.parametrize("key", list(metadata()))
def test_missing_metadata(key: str) -> None:
    evidence = metadata()
    del evidence[key]
    assert not valid_discovery(ENDPOINTS.copy(), evidence)


@pytest.mark.parametrize("value", [None, [], "json", True])
def test_non_objects(value: object) -> None:
    assert not valid_discovery(value, metadata())
    assert not valid_discovery(ENDPOINTS.copy(), value)


def provider_response() -> bytes:
    """Synthetic Authentik-shaped response, not captured live evidence."""
    from pathlib import Path

    return (Path(__file__).parent.parent / "fixtures/monori/discovery.json").read_bytes()


def test_provider_response() -> None:
    from ci.quality.monori_discovery import valid_discovery_response

    assert valid_discovery_response(provider_response(), metadata())


@pytest.mark.parametrize("key", tuple(ENDPOINTS))
def test_duplicate_provider_fields(key: str) -> None:
    import json

    from ci.quality.monori_discovery import valid_discovery_response

    body = provider_response()
    for value in [ENDPOINTS[key], "https://example.invalid/"]:
        duplicate = json.dumps(key) + ":" + json.dumps(value) + ","
        assert not valid_discovery_response(b"{" + duplicate.encode() + body[1:], metadata())


@pytest.mark.parametrize("key", tuple(ENDPOINTS))
@pytest.mark.parametrize(
    "origin",
    [
        "https://auth.socrat.alchemmist.xyz.evil.invalid",
        "https://auth.socrat.alchemmist.xyz@evil.invalid",
        "http://auth.socrat.alchemmist.xyz",
        "https://example.invalid",
    ],
)
def test_provider_cross_origin_aliases(key: str, origin: str) -> None:
    import json

    from ci.quality.monori_discovery import HOST, valid_discovery_response

    document = json.loads(provider_response())
    document[key] = document[key].replace(HOST, origin)
    assert not valid_discovery_response(json.dumps(document).encode(), metadata())


@pytest.mark.parametrize("body", [b"{", b"\xff", b"[]", b" " * 65537, b"[" * 2000])
def test_invalid_or_unbounded_response(body: bytes) -> None:
    from ci.quality.monori_discovery import valid_discovery_response

    assert not valid_discovery_response(body, metadata())
