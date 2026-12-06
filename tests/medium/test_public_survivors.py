"""Offline checks for single-entrance DNS acceptance and inventory coverage."""

import sys
from pathlib import Path
from typing import cast

import pytest
import yaml

from ci.quality import public_survivors as audit
from ci.quality.closed_root_backend import entries, view
from ci.quality.public_web import CATALOG

EXIT_USAGE = 2


def test_all_route_owners_have_three_cases() -> None:
    """Report exclusions, reserved names and separate VPN paths rather than dropping them."""
    catalog = yaml.safe_load(CATALOG.read_text())
    rows = audit.cases(catalog)
    assert len(rows) == 3 * sum(len(hosts) for hosts in catalog["hosts"].values())
    for site in ("home", "nl", "moscow"):
        assert rows["monori", "monori.alchemmist.xyz", site] == "unverified"
    assert rows["traefik-edge", "vpn.alchemmist.xyz", "home"] == "dedicated VPN path"
    assert rows["schoolbot", "bot.sch1357.ru", "moscow"] == "reserved"
    for ns in ("socrat-home", "rustfs"):
        assert rows[ns, "socrat.alchemmist.xyz", "moscow"] == "unverified"


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({audit.ENTRIES["moscow"]}, 0),
        (set(audit.ENTRIES.values()), 1),
        ({audit.ENTRIES["moscow"], "::1"}, 1),
        (set(), 1),
    ],
)
def test_dns_requires_only_survivor(
    monkeypatch: pytest.MonkeyPatch, answers: set[str], code: int
) -> None:
    """A dead second address, IPv6 alternative or empty result cannot pass this gate."""
    monkeypatch.setattr(sys, "argv", ["audit", "--dns", "blog", "alchemmist.xyz", "moscow"])
    monkeypatch.setattr(audit, "dns_view", lambda _host: answers)
    assert audit.main() == code


def test_reserved_case_is_not_queried(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A known but unpublished case is a usage error, not a failed DNS lookup."""
    monkeypatch.setattr(sys, "argv", ["audit", "--dns", "schoolbot", "bot.sch1357.ru", "home"])
    monkeypatch.setattr(audit, "dns_view", lambda _host: pytest.fail("unexpected DNS lookup"))
    with pytest.raises(SystemExit) as exc:
        audit.main()
    assert exc.value.code == EXIT_USAGE
    assert "not eligible for a DNS check: reserved" in capsys.readouterr().err


@pytest.mark.parametrize("entry", ["home", "nl", "moscow"])
def test_schoolbot_external_authority_is_not_a_self_ip_case(
    monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Even a HOME-only client match must not certify DNS we do not publish."""
    from ci.quality.public_web import replica_values

    catalog = yaml.safe_load(CATALOG.read_text())
    host = "inform.sch1357.ru"
    assert audit.cases(catalog)["schoolbot", host, entry] == "external DNS; not a self-IP case"
    values = replica_values(catalog, catalog["replicas"][entry], 42)
    assert host in entries(view(values["publications"])["schoolbot"])
    assert "sch1357.ru" not in cast("str", values["zoneFile"])
    monkeypatch.setattr(sys, "argv", ["audit", "--dns", "schoolbot", host, entry])
    monkeypatch.setattr(audit, "dns_view", lambda _: pytest.fail("unexpected lookup"))
    with pytest.raises(SystemExit) as exc:
        audit.main()
    assert exc.value.code == EXIT_USAGE


def test_unknown_survivor_lists_valid_entries(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explain survivor spelling errors before attempting a lookup."""
    monkeypatch.setattr(sys, "argv", ["audit", "--dns", "blog", "alchemmist.xyz", "nl-only"])
    with pytest.raises(SystemExit) as exc:
        audit.main()
    assert exc.value.code == EXIT_USAGE
    message, _, choices = capsys.readouterr().err.strip().rpartition("; choose from ")
    assert "Unknown survivor 'nl-only'" in message
    assert set(choices.split(", ")) == set(audit.ENTRIES)


@pytest.mark.parametrize(
    ("status", "ct", "body", "outcome"),
    [
        (200, "application/json; charset=utf-8", b'{"ok":true}', "accept"),
        (302, "application/json", b'{"ok":true}', "reject"),
        (200, "text/html", b'{"ok":true}', "reject"),
        (200, "application/json", b'{"ok":1}', "reject"),
        (200, "application/json", b'{"ok":false,"ok":true}', "reject"),
        (200, "application/json", b'{"ok":true}' + b" " * 8192, "reject"),
    ],
)
def test_schoolbot_anonymous_payload(status: int, ct: str, body: bytes, outcome: str) -> None:
    """Only an exact-length anonymous JSON payload is healthy."""
    from ci.quality.schoolbot_entry_health import healthy

    assert healthy(status, ct, body) is (outcome == "accept")


def test_closed_schoolbot_probe_only_uses_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ci.quality import schoolbot_entry_health as health

    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(yaml.safe_dump({"hosts": {"schoolbot": {health.HOST: {"dns": "external"}}}}))
    monkeypatch.setattr(health, "CATALOG", catalog)
    calls: list[tuple[str, int]] = []

    def probe(ip: str, port: int) -> str:
        calls.append((ip, port))
        return "tls-verification-failed-18"

    monkeypatch.setattr(health, "probe", probe)
    monkeypatch.setattr(sys, "argv", ["health", "--local-port", "10443"])
    assert health.main() == 1
    assert calls == [("127.0.0.1", 10443)]


@pytest.mark.parametrize(
    ("length", "outcome"), [(11, "accept"), (12, "reject"), (100000, "reject")]
)
def test_schoolbot_body_must_match_advertised_length(length: int, outcome: str) -> None:
    """Only responses sized as their Content-Length survive the boundary."""
    import http.client
    import io
    from unittest.mock import Mock

    from ci.quality.schoolbot_entry_health import response_healthy

    head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {length}\r\n\r\n"
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(head.encode() + b'{"ok":true}')
    with http.client.HTTPResponse(sock) as response:
        response.begin()
        assert response_healthy(response) is (outcome == "accept")


def test_no_length_short_read_does_not_hide_following_body() -> None:
    from unittest.mock import Mock

    from ci.quality.schoolbot_entry_health import response_healthy

    response = Mock(status=200)
    response.getheader.side_effect = lambda name, default=None: (
        "application/json" if name == "Content-Type" else default
    )
    response.read.side_effect = [b'{"ok":true}', b"x"]
    assert not response_healthy(response)


@pytest.mark.parametrize("bad", ["null", "hosts: []", "hosts: {schoolbot: {}}"])
def test_missing_schoolbot_policy_is_a_cli_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad: str
) -> None:
    from ci.quality import schoolbot_entry_health as health

    f = tmp_path / "catalog.yaml"
    f.write_text(bad)
    monkeypatch.setattr(health, "CATALOG", f)
    monkeypatch.setattr(sys, "argv", ["health", "--public"])
    with pytest.raises(SystemExit) as e:
        health.main()
    assert e.value.code == EXIT_USAGE
