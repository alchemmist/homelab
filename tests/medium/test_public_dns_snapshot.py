"""Exact wire-view controls for the public authority observation (no DNS in CI)."""

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
from types import SimpleNamespace
from typing import cast

import pytest
import yaml

from ci.quality import common
from ci.quality import public_dns_snapshot as snap
from ci.quality.public_web import CATALOG

HOST = "www.alchemmist.xyz"
A = """;; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 12
;; flags: qr aa; QUERY: 1, ANSWER: 1, AUTHORITY: 0, ADDITIONAL: 0
;; QUESTION SECTION:
;www.alchemmist.xyz. IN A
;; ANSWER SECTION:
www.alchemmist.xyz. 60 IN A 192.0.2.1
"""
EMPTY = (
    A.replace("ANSWER: 1", "ANSWER: 0")
    .split(";; ANSWER SECTION:")[0]
    .replace(" IN A\n", " IN AAAA\n")
    .replace("AUTHORITY: 0", "AUTHORITY: 1")
    + ";; AUTHORITY SECTION:\n"
    "alchemmist.xyz. 60 IN SOA ns1.alchemmist.xyz. "
    "hostmaster.alchemmist.xyz. 12 60 30 604800 60\n"
)


def test_address_and_nodata() -> None:
    assert snap.addresses(A, HOST, "A") == ["192.0.2.1"]
    assert snap.addresses(EMPTY, HOST, "AAAA") == []
    multi = (
        A.replace("ANSWER: 1", "ANSWER: 2") + "www.alchemmist.xyz. 60 IN A 192.0.2.2\n"
    )
    assert snap.addresses(multi, HOST, "A") == ["192.0.2.1", "192.0.2.2"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        pytest.param(A + A, "no complete NOERROR reply", id="two-headers"),
        pytest.param(
            A.replace("qr aa", "qr"), "not strictly authoritative", id="no-aa"
        ),
        pytest.param(
            A.replace("qr aa", "qr aa tc"), "not strictly authoritative", id="tc"
        ),
        pytest.param(
            A.replace("qr aa", "qr aa ra"), "not strictly authoritative", id="ra"
        ),
        pytest.param(
            A.replace("NOERROR", "NXDOMAIN"), "no complete NOERROR reply", id="nxdomain"
        ),
        pytest.param(
            A.replace("ANSWER: 1", "ANSWER: 0"),
            "invalid NODATA authority proof",
            id="empty-with-section",
        ),
        pytest.param(
            A.replace("ANSWER SECTION", "AUTHORITY SECTION"),
            "missing answer section",
            id="authority-section",
        ),
        pytest.param(
            A.replace(";www.", ";other."), "question mismatch", id="other-question"
        ),
        pytest.param(
            A.replace(" IN A 192.0.2.1", " IN CNAME other.example."),
            "non-address or indirect answer",
            id="cname",
        ),
        pytest.param(
            EMPTY + "www.alchemmist.xyz. 60 IN AAAA ::1",
            "question mismatch",
            id="nodata-with-row",
        ),
    ],
)
def test_reject_incomplete_or_wrong_rrset(bad: str, reason: str) -> None:
    with pytest.raises(ValueError, match=re.escape(reason)):
        snap.addresses(bad, HOST, "A")


def test_exact_managed_names() -> None:
    cat = yaml.safe_load(CATALOG.read_text())
    names = snap.questions(cat)
    assert len(names) == len(set(names))
    assert "inform.sch1357.ru" not in names
    assert "vpn.alchemmist.xyz" not in names
    assert HOST in names
    cat["hosts"]["schoolbot"]["inform.sch1357.ru"]["dns"] = "managed"
    with pytest.raises(ValueError, match=r"unexpected managed DNS name$"):
        snap.questions(cat)


@pytest.mark.parametrize(
    ("mode", "expected"), [("agreed", 0), ("self", 1), ("dual", 1), ("incomplete", 1), ("ipv6", 1)]
)
def test_cli_only_accepts_full_agreed_observation(
    monkeypatch: pytest.MonkeyPatch, mode: str, expected: int
) -> None:
    def observe(
        site: str, ip: str, names: list[str]
    ) -> tuple[str, dict[str, dict[str, list[str] | None]]]:
        rows: dict[str, dict[str, list[str] | None]] = {
            h + "/" + t: {"A": [ip], "AAAA": []} for h in names for t in ("udp", "tcp")
        }
        if mode != "self":
            for key in rows:
                rows[key] = {"A": ["109.173.40.247"], "AAAA": []}
        if site == "nl" and mode not in {"self", "agreed"}:
            drift: dict[str, dict[str, list[str] | None]] = {
                "dual": {"A": [ip, "192.0.2.1"], "AAAA": []},
                "incomplete": {"A": [ip], "AAAA": None},
                "ipv6": {"A": [ip], "AAAA": ["::1"]},
            }
            rows[HOST + "/tcp"] = drift[mode]
        return site, rows

    monkeypatch.setattr(snap, "observe", observe)
    assert snap.main() == expected


@pytest.mark.parametrize(
    "bad",
    [
        EMPTY.split(";; AUTHORITY SECTION:")[0],
        EMPTY.replace("AUTHORITY: 1", "AUTHORITY: 0"),
        EMPTY.replace("alchemmist.xyz. 60 IN SOA", "other.xyz. 60 IN SOA"),
        EMPTY.replace("ns1.", "ns3."),
        EMPTY.replace("604800", "4294967296"),
        EMPTY + "unreviewed. 60 IN NS ns1.alchemmist.xyz.",
    ],
)
def test_require_complete_negative_proof(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid NODATA authority proof"):
        snap.addresses(bad, HOST, "AAAA")


def test_authority_section_is_requested_on_both_transports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def run(args: list[str], *, timeout: float) -> SimpleNamespace:
        """Fake one dig invocation, recording transport and query kind."""
        assert timeout > 0
        assert "+authority" in args
        assert "+noedns" in args
        assert "+norecurse" in args
        assert args[1] == "@192.0.2.1"
        assert args[-2] == HOST + "."
        calls.append((args[2], args[-1]))
        return SimpleNamespace(stdout=EMPTY if args[-1] == "AAAA" else A)

    monkeypatch.setattr(common, "command", run)
    site, rows = snap.observe("home", "192.0.2.1", [HOST])
    assert site == "home"
    assert rows == {
        HOST + "/" + p: {"A": ["192.0.2.1"], "AAAA": []} for p in ("udp", "tcp")
    }
    assert calls == [(p, k) for p in ("+notcp", "+tcp") for k in ("A", "AAAA")]


def test_mixed_case_soa_names() -> None:
    leading, soa = EMPTY.split(";; AUTHORITY SECTION:\n")
    assert (
        snap.addresses(leading + ";; AUTHORITY SECTION:\n" + soa.upper(), HOST, "AAAA")
        == []
    )


def test_soa_identity_matches_legacy_zone_renderer() -> None:
    import runpy
    from pathlib import Path

    render = cast(
        "Callable[[int, bool, bool], str]",
        runpy.run_path(
            str(
                Path(__file__).resolve().parents[2]
                / "ansible/scripts/public_dns_zone.py"
            )
        )["render"],
    )

    home_up = True
    vps_up = True
    zone = render(123, home_up, vps_up)
    (soa,) = [
        line.split() for line in zone.splitlines() if line.startswith("@ IN SOA ")
    ]
    assert soa[3:5] == ["ns1.alchemmist.xyz.", "hostmaster.alchemmist.xyz."]


def test_other_zone_question_cannot_use_our_soa() -> None:
    with pytest.raises(ValueError, match="invalid NODATA authority proof"):
        snap.addresses(
            EMPTY.replace(";www.alchemmist.xyz.", ";notalchemmist.xyz."),
            "notalchemmist.xyz",
            "AAAA",
        )


@pytest.mark.parametrize("ttl", ["not-a-number", "2147483648"])
def test_reject_invalid_soa_rr_ttl(ttl: str) -> None:
    with pytest.raises(ValueError, match="invalid NODATA authority proof"):
        snap.addresses(EMPTY.replace(" 60 IN SOA", " " + ttl + " IN SOA"), HOST, "AAAA")


def test_unreviewed_dnssec_denial_is_not_silently_skipped() -> None:
    wire = (
        EMPTY.replace("AUTHORITY: 1", "AUTHORITY: 2")
        + "www.alchemmist.xyz. 60 IN NSEC x.alchemmist.xyz. A NSEC\n"
    )
    with pytest.raises(ValueError, match="invalid NODATA authority proof"):
        snap.addresses(wire, HOST, "AAAA")


def test_positive_with_authority_has_a_distinct_reason() -> None:
    wire = (
        A.replace("AUTHORITY: 0", "AUTHORITY: 1")
        + ";; AUTHORITY SECTION:\nalchemmist.xyz. 60 IN NS ns1.alchemmist.xyz.\n"
    )
    with pytest.raises(
        ValueError, match="unexpected authority section on positive answer"
    ):
        snap.addresses(wire, HOST, "A")


def test_unsupported_positive_authority_does_not_erase_neighbor_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        """Fake dig, answering the TCP A query with an authority-only reply."""
        wire = A if args[-1] == "A" else EMPTY
        if args[-1] == "A" and args[2] == "+tcp":
            wire = (
                wire.replace("AUTHORITY: 0", "AUTHORITY: 1") + ";; AUTHORITY SECTION:\n"
                "alchemmist.xyz. 60 IN NS ns1.alchemmist.xyz.\n"
            )
        return SimpleNamespace(stdout=wire)

    monkeypatch.setattr(common, "command", run)
    _, rows = snap.observe("home", "192.0.2.1", [HOST])
    assert rows == {
        HOST + "/udp": {"A": ["192.0.2.1"], "AAAA": []},
        HOST + "/tcp": {"A": None, "AAAA": []},
    }


def test_soa_ttl_and_serial_have_distinct_inclusive_upper_bounds() -> None:
    wire = EMPTY.replace(" 60 IN SOA", " 2147483647 IN SOA").replace(
        " 12 60 30", " 4294967295 60 30"
    )
    assert snap.addresses(wire, HOST, "AAAA") == []


@pytest.mark.parametrize("mode", ["empty", "missing-row", "extra-row", "wrong-site"])
def test_cli_rejects_incomplete_or_inconsistent_sample(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    def observe(
        site: str, ip: str, names: list[str]
    ) -> tuple[str, dict[str, dict[str, list[str] | None]]]:
        rows: dict[str, dict[str, list[str] | None]] = {
            h + "/" + p: {"A": [ip], "AAAA": []} for h in names for p in ("udp", "tcp")
        }
        if site == "nl":
            if mode == "empty":
                rows.clear()
            elif mode == "missing-row":
                rows.pop(HOST + "/tcp")
            elif mode == "extra-row":
                rows[HOST + "/other"] = {"A": [ip], "AAAA": []}
            else:
                site = "home"
        return site, rows

    monkeypatch.setattr(snap, "observe", observe)
    assert snap.main() == 1


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (RuntimeError("dig failed (exit 9); no fallback"), "dig-no-reply"),
        (ValueError("fixture-private-detail"), "reply-rejected"),
        (OSError("fixture-private-detail"), "observer-error"),
    ],
)
def test_failed_observation_reports_category_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc: Exception,
    reason: str,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(common, "command", fail)
    _, rows = snap.observe("home", "192.0.2.1", [HOST])
    assert all(v == {"A": None, "AAAA": None} for v in rows.values())
    assert capsys.readouterr().err.splitlines() == [
        f"dns-wire-miss home {HOST} {proto} {kind} {reason}"
        for proto in ("udp", "tcp")
        for kind in ("A", "AAAA")
    ]
