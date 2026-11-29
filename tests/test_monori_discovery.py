"""Offline exact issuer and trusted collection metadata contracts."""

import pytest

from ci.quality.monori_discovery import DISCOVERY_URL, ENDPOINTS, valid_discovery


def metadata():
    """Return synthetic trusted collector metadata."""
    return dict(url=DISCOVERY_URL, status=200, tls_verified=True,
                redirects_followed=False, content_type="application/json; charset=utf-8")


def test_exact_contract():
    assert valid_discovery(dict(ENDPOINTS), metadata())


@pytest.mark.parametrize("key", ENDPOINTS)
@pytest.mark.parametrize("suffix", ["?next=login", "#fragment", "extra", " "])
def test_endpoint_drift(key, suffix):
    document = dict(ENDPOINTS)
    document[key] += suffix
    assert not valid_discovery(document, metadata())


@pytest.mark.parametrize("key,value", [
    ("url", "https://example.invalid/discovery"), ("status", 302),
    ("status", "200"), ("tls_verified", False), ("tls_verified", 1),
    ("redirects_followed", True), ("content_type", "text/html"),
])
def test_untrusted_metadata(key, value):
    evidence = metadata()
    evidence[key] = value
    assert not valid_discovery(dict(ENDPOINTS), evidence)


@pytest.mark.parametrize("key", list(metadata()))
def test_missing_metadata(key):
    evidence = metadata()
    del evidence[key]
    assert not valid_discovery(dict(ENDPOINTS), evidence)


@pytest.mark.parametrize("value", [None, [], "json", True])
def test_non_objects(value):
    assert not valid_discovery(value, metadata())
    assert not valid_discovery(dict(ENDPOINTS), value)
