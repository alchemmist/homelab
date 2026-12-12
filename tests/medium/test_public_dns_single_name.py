"""Medium-suite trust checks for the offline public single-name DNS rehearsal."""

import hashlib
import runpy
from typing import cast

import pytest
import yaml

from ci.quality import public_dns_single_name as audit

MIN_COMPATIBLE_INPUT_STATES = 2


def test_legacy_digest_accepts_one_owner_only() -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    serial = 42
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    old = render(serial, home_up=True, vps_up=True, monori_health=(True, False))
    digest = hashlib.sha256(old.encode()).hexdigest()
    res = audit.rehearse(cat, "moscow", serial, digest)
    assert res["candidate"] == [cat["replicas"]["moscow"]["publicIP"]]
    assert set(cast("list[str]", res["previous"])) == {
        cat["replicas"][s]["publicIP"] for s in ("home", "nl")
    }
    for n, d in [(serial, "0" * 64), (serial + 1, digest), (0, digest)]:
        with pytest.raises(ValueError, match=r"invalid serial or digest|zone digest"):
            audit.rehearse(cat, "moscow", n, d)
    cat["hosts"]["blog"][audit.HOST]["dns"] = "external"
    with pytest.raises(ValueError, match="unreviewed ordinary name"):
        audit.rehearse(cat, "home", serial, digest)


def test_reject_unrelated_or_duplicate_records() -> None:
    old = "www IN A 192.0.2.1\n@ IN MX 10 mail\n"
    new = old.replace("192.0.2.1", "192.0.2.2")
    for drift in (
        new + "@ IN MX 10 mail\n",
        new.replace("MX", "NS"),
        new + "www IN A 192.0.2.2\n",
        new.replace("www IN A", "other IN A"),
    ):
        with pytest.raises(ValueError, match="unexpected zone delta"):
            audit.delta(old, drift, "192.0.2.2", 1)


def test_preserve_order_and_do_not_infer_unique_health_from_identical_bytes() -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    legacy = render(42, home_up=True, vps_up=True, monori_health=(False, False))
    assert legacy == render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(legacy.encode()).hexdigest()
    compatible = cast("int", audit.rehearse(cat, "home", 42, digest)["compatibleInputStates"])
    assert compatible >= MIN_COMPATIBLE_INPUT_STATES
    with pytest.raises(ValueError, match="unexpected zone delta"):
        audit.delta(
            "www IN A 192.0.2.1\n$TTL 60\n@ IN MX 10 mail\n",
            "www IN A 192.0.2.2\n@ IN MX 10 mail\n$TTL 60\n",
            "192.0.2.2",
            42,
        )


def test_dns_rehearsal_rejects_changed_owner_before_matching_known_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    docs = audit.owner_render(owner="blog")
    ing = next(d for d in docs if d["kind"] == "Ingress")
    spec = cast("dict[str, object]", ing["spec"])
    rules = cast("list[dict[str, object]]", spec["rules"])
    http = cast("dict[str, object]", rules[1]["http"])
    paths = cast("list[dict[str, object]]", http["paths"])
    paths[0]["path"] = "/posts"

    def stubbed_rendered_docs(**_ignored: object) -> "list[dict[str, object]]":
        return docs

    monkeypatch.setattr(audit, "owner_render", stubbed_rendered_docs)
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    digest = hashlib.sha256(render(42, home_up=True, vps_up=True).encode()).hexdigest()
    with pytest.raises(ValueError, match="blog release"):
        audit.rehearse(cat, "home", 42, digest)


@pytest.mark.parametrize("site", ["home", "nl", "moscow"])
def test_monori_delta_binds_owner_and_preserves_neighbors(site: str) -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    old = render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(old.encode()).hexdigest()
    ip = cat["replicas"][site]["publicIP"]
    e = audit.rehearse(cat, site, 42, digest, record="monori")
    assert e["host"] == "monori.alchemmist.xyz"
    assert e["candidate"] == [ip]
    assert set(cast("list[str]", e["previous"])) == {
        cat["replicas"][s]["publicIP"] for s in ("home", "moscow")
    }
    candidate = render(
        42,
        home_up=True,
        vps_up=True,
        monori_health=(True, True),
        web_answers={"monori": ip, "www": ip},
    )
    with pytest.raises(ValueError, match="unexpected zone delta"):
        audit.delta(old, candidate, ip, 42, record="monori")
    cat["hosts"]["monori"]["monori.alchemmist.xyz"]["tlsSourceName"] = "other"
    with pytest.raises(ValueError, match="unreviewed ordinary name"):
        audit.rehearse(cat, site, 42, digest, record="monori")


def test_same_summary_but_different_candidate_bytes_is_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    cat = yaml.safe_load(audit.CATALOG.read_text())
    old = "monori IN A 192.0.2.1\n@ IN MX 10 mail\n"
    digest = hashlib.sha256(old.encode()).hexdigest()

    def render(
        _serial: int,
        *,
        home_up: bool,
        vps_up: bool,
        monori_health: "tuple[bool, bool]",
        web_answers: "dict[str, str] | None" = None,
    ) -> str:
        if web_answers is None:
            return old if home_up and vps_up else ""
        owner = "monori IN A " + web_answers["monori"] + "\n"
        other = "@ IN MX 10 mail\n"
        return owner + other if monori_health[1] else other + owner

    monkeypatch.setattr(audit, "runpy", SimpleNamespace(run_path=lambda _: {"render": render}))
    with pytest.raises(ValueError, match="ambiguous candidate"):
        audit.rehearse(cat, "nl", 42, digest, record="monori")
