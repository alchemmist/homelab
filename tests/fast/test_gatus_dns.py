"""Protect scheduled Gatus destinations without contacting production."""

import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

CONFIG = Path(__file__).resolve().parents[2] / "charts/uptime-kuma/charts/gatus/files/config.yaml"
LABEL = r"[a-z](?:[a-z0-9-]*[a-z0-9])?"


REVIEWED_NAMESPACES = {
    "automation",
    "blog",
    "cats",
    "cattle-monitoring-system",
    "cattle-system",
    "format-quorum",
    "harbor",
    "identity",
    "llm",
    "lms",
    "monori",
    "pr-agent",
    "remark42",
    "socrat-home",
    "syncthing",
    "umami",
    "venice-api",
    "wiki",
    "wishlist",
}


def test_gatus_uses_service_names_or_public_https() -> None:
    """Keep internal HTTP on Service DNS and preserve the public HTTPS identity."""
    endpoints = yaml.safe_load(CONFIG.read_text())["endpoints"]
    assert endpoints
    for endpoint in endpoints:
        target = urlsplit(endpoint["url"])
        assert target.username is None
        assert target.password is None
        assert target.hostname
        if target.scheme == "http":
            assert re.fullmatch(rf"{LABEL}\.{LABEL}(?:\.svc\.cluster\.local)?", target.hostname)
            assert target.hostname.split(".")[1] in REVIEWED_NAMESPACES
        else:
            assert target.scheme == "https"
            assert re.fullmatch(rf"(?:{LABEL}\.)*alchemmist\.xyz", target.hostname)


def test_file_sync_checks_device_not_gateway() -> None:
    """A constant gateway 200 is not Syncthing readiness."""
    endpoints = yaml.safe_load(CONFIG.read_text())["endpoints"]
    (device,) = [
        item for item in endpoints if (item["group"], item["name"]) == ("Network", "File sync A")
    ]
    url = urlsplit(device["url"])
    assert url.hostname in {
        "syncthing-sync-0.syncthing",
        "syncthing-sync-0.syncthing.svc.cluster.local",
    }
    assert (url.scheme, url.port or 80, url.path) == ("http", 80, "/rest/noauth/health")
    assert not url.query
    assert not url.fragment
    assert device["conditions"] == ["[STATUS] == 200"]
    assert device["client"]["ignore-redirect"] is True
