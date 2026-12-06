"""Exercise rejection of plausible but insufficient private DNS proof."""

import re
import sys
from pathlib import Path

import pytest
import yaml

from ci.quality import common as audit_common
from ci.quality import private_dns_answers as audit
from ci.quality.private_dns_answers import check_reply
from ci.quality.public_web import CATALOG

REPLY = """;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 15
;; flags: qr aa; QUERY: 1, ANSWER: 1, AUTHORITY: 0, ADDITIONAL: 0
;; QUESTION SECTION:
;example.test. IN A

;; ANSWER SECTION:
example.test. 60 IN A 192.0.2.1
"""


def test_batch() -> None:
    check_reply(
        REPLY + REPLY.replace("example.test.", "two.test."),
        ["example.test", "two.test"],
        "192.0.2.1",
    )


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        pytest.param("", "incomplete dig batch", id="empty"),
        pytest.param(
            REPLY.replace("qr aa", "qr"),
            "example.test: not a complete authoritative response",
            id="no-aa",
        ),
        pytest.param(
            REPLY.replace("qr aa", "qr aa tc"),
            "example.test: not a complete authoritative response",
            id="tc",
        ),
        pytest.param(
            REPLY.replace("NOERROR", "SERVFAIL"),
            "example.test: not a complete authoritative response",
            id="servfail",
        ),
        pytest.param(
            REPLY.replace(";example.test.", ";other.test."),
            "example.test: unexpected question or answer count",
            id="other-question",
        ),
        pytest.param(
            REPLY.replace("192.0.2.1", "192.0.2.2"),
            "example.test: answer does not equal the replica address",
            id="wrong-ip",
        ),
        pytest.param(
            REPLY + "example.test. 60 IN A 192.0.2.2\n",
            "example.test: unexpected question or answer count",
            id="extra-row",
        ),
    ],
)
def test_not_acceptance(result: str, reason: str) -> None:
    with pytest.raises(ValueError, match=re.escape(reason)):
        check_reply(result, ["example.test"], "192.0.2.1")


@pytest.mark.parametrize("failed", [None, ("home", "udp"), ("nl", "tcp")])
def test_all_sites_attempted_without_partial_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failed: tuple[str, str] | None,
) -> None:
    seen: list[tuple[str, str]] = []

    def run(
        pod: str,
        label: str,
        _entry: dict[str, object],
        names: list[str],
        transport: str,
    ) -> None:
        """Stand in for check_case and record each attempted site/transport pair."""
        assert pod == "fixture"
        assert "inform.sch1357.ru" not in names
        assert "venice.socrat.alchemmist.xyz" in names
        seen.append((label, transport))
        if seen[-1] == failed:
            message = "invalid batch"
            raise ValueError(message)

    expected = [(label, t) for label in ("home", "nl", "moscow") for t in ("udp", "tcp")]
    assert audit.KUBE == [
        "kubectl",
        "--context=Socrat",
        "--namespace",
        "public-dns-rehearsal",
    ]
    monkeypatch.setattr(audit, "check_case", run)
    monkeypatch.setattr(sys, "argv", ["probe", "fixture"])
    assert audit.main() == int(failed is not None)
    assert len(seen) == len(expected)
    assert set(seen) == set(expected)
    assert capsys.readouterr().out.count("not verified") == int(failed is not None)


NODATA = """;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 15
;; flags: qr aa; QUERY: 1, ANSWER: 0, AUTHORITY: 1, ADDITIONAL: 0
;; QUESTION SECTION:
;monori.alchemmist.xyz. IN AAAA
;; AUTHORITY SECTION:
alchemmist.xyz. 60 IN SOA ns1.alchemmist.xyz. hostmaster.alchemmist.xyz. 2026112601 60 30 604800 60
"""


def test_private_aaaa_accepts_maximum_record_ttl_and_unsigned_serial() -> None:
    wire = NODATA.replace("60 IN SOA", "2147483647 IN SOA").replace("2026112601", "4294967295")
    audit.check_empty_aaaa(wire, ["monori.alchemmist.xyz"])


def test_private_aaaa_nodata() -> None:
    audit.check_empty_aaaa(NODATA, ["monori.alchemmist.xyz"])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("NOERROR", "NXDOMAIN"),
        ("qr aa", "qr"),
        ("qr aa", "qr aa tc"),
        ("ANSWER: 0", "ANSWER: 1"),
        ("AUTHORITY: 1", "AUTHORITY: 0"),
        ("IN AAAA", "IN A"),
        (";monori.", ";cats."),
        ("ns1.", "ns3."),
        ("xyz. 60 IN SOA", "other. 60 IN SOA"),
        ("60 IN SOA", "2147483648 IN SOA"),
        ("2026112601", "4294967296"),
        ("604800", "4294967296"),
        (" 30 ", " -1 "),
    ],
)
def test_private_aaaa_refuses_incomplete_or_wrong_evidence(old: str, new: str) -> None:
    with pytest.raises(ValueError, match="invalid AAAA"):
        audit.check_empty_aaaa(NODATA.replace(old, new), ["monori.alchemmist.xyz"])


def test_private_aaaa_dig_batch_separators_and_missing_neighbor() -> None:
    wire = ";; Got answer:\n" + NODATA + "\n;; Got answer:\n" + NODATA.replace(";monori.", ";cats.")
    names = ["monori.alchemmist.xyz", "cats.alchemmist.xyz"]
    audit.check_empty_aaaa(wire, names)
    with pytest.raises(ValueError, match="incomplete AAAA batch"):
        audit.check_empty_aaaa(NODATA, names)


@pytest.mark.parametrize("prefix", [";; partial reply\n", "unframed bytes\n"])
def test_private_aaaa_does_not_discard_unaccounted_prefix(prefix: str) -> None:
    with pytest.raises(ValueError, match="incomplete AAAA batch"):
        audit.check_empty_aaaa(prefix + NODATA, ["monori.alchemmist.xyz"])


def test_aaaa_validator_accepts_each_committed_authority_soa() -> None:
    fleet = (
        Path(__file__).resolve().parents[1] / "deploy/public-web/private-dns-fleet/resources.yaml"
    )
    seen = []
    for resource in yaml.safe_load_all(fleet.read_text(encoding="utf-8")):
        if resource["kind"] != "ConfigMap" or "db.alchemmist.xyz" not in resource["data"]:
            continue
        zone = resource["data"]["db.alchemmist.xyz"].splitlines()
        (origin,) = [line.split()[1] for line in zone if line.startswith("$ORIGIN ")]
        (ttl,) = [line.split()[1] for line in zone if line.startswith("$TTL ")]
        (soa,) = [line for line in zone if line.startswith("@ IN SOA ")]
        wire = origin + " " + ttl + " " + soa.removeprefix("@ ").replace("(", "").replace(")", "")
        audit.check_empty_aaaa(
            NODATA.split(";; AUTHORITY SECTION:\n", 1)[0] + ";; AUTHORITY SECTION:\n" + wire + "\n",
            ["monori.alchemmist.xyz"],
        )
        seen.append(resource["metadata"]["name"])
    replicas = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))["replicas"]
    expected = sorted("authority-" + site + "-dns" for site in replicas)
    assert bool(expected)
    assert sorted(seen) == expected


@pytest.mark.parametrize("prefix", [";; partial reply\n", "unframed bytes\n"])
def test_a_rejects_unaccounted_question_prefix(prefix: str) -> None:
    with pytest.raises(ValueError, match="incomplete dig batch"):
        check_reply(prefix + REPLY, ["example.test"], "192.0.2.1")


def test_a_accepts_dig_batch_separators() -> None:
    check_reply(";; Got answer:\n" + REPLY, ["example.test"], "192.0.2.1")


@pytest.mark.parametrize("transport", ["TCP", "", "quic"])
def test_unknown_transport_rejected_before_commands(
    monkeypatch: pytest.MonkeyPatch, transport: str
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("invalid transport must not execute commands")

    monkeypatch.setattr(audit_common, "command", forbidden)
    with pytest.raises(ValueError, match="unsupported DNS transport"):
        audit.check_case("fixture", "home", {}, ["example.test"], transport)


def test_a_rejects_interleaved_question_sections() -> None:
    """A later question must not be silently attributed to the next response."""
    wire = (
        REPLY
        + ";; QUESTION SECTION:\n;two.test. IN A\n"
        + REPLY.replace("example.test.", "two.test.")
        + ";; QUESTION SECTION:\n;example.test. IN A\n"
    )
    with pytest.raises(
        ValueError, match=re.escape("example.test: missing question or answer section")
    ):
        check_reply(wire, ["example.test", "two.test"], "192.0.2.1")
