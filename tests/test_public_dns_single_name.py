"""Offline single-name DNS rehearse/delta regressions."""

import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from ci.quality import public_dns_single_name as audit
from ci.quality.closed_root_owners import owner_render

ZONE_SCRIPT = Path(__file__).resolve().parents[1] / "ansible/scripts/public_dns_zone.py"
MIN_COMPATIBLE_STATES = 2


def view(payload: object) -> dict[str, object]:
    """Narrow an untyped YAML/JSON mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a mapping, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def entries(payload: object) -> list[object]:
    """Narrow an untyped YAML/JSON array before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected a list, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def zone_module() -> ModuleType:
    """Load the reviewed zone renderer module from the ansible script."""
    spec = importlib.util.spec_from_file_location("public_dns_zone", ZONE_SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    module_loader = spec.loader
    assert module_loader is not None
    module_loader.exec_module(module)
    return module


def catalog() -> dict[str, object]:
    """Load the reviewed replica catalog mapping."""
    loaded = yaml.safe_load(audit.CATALOG.read_text())
    return view(loaded)


def replica_ip(cat: dict[str, object], site: str) -> object:
    """Return the public IP catalog entry for one site."""
    return view(view(cat["replicas"])[site])["publicIP"]


def test_legacy_digest_accepts_one_owner_only() -> None:
    """The legacy digest passes only with the reviewed owner configuration."""
    cat = catalog()
    serial = 42
    zone = zone_module()
    old = zone.render(serial, home_up=True, vps_up=True, monori_health=(True, False))
    digest = hashlib.sha256(old.encode()).hexdigest()
    res = audit.rehearse(cat, "moscow", serial, digest)
    assert res["candidate"] == [replica_ip(cat, "moscow")]
    assert {str(item) for item in entries(res["previous"])} == {
        str(replica_ip(cat, site)) for site in ("home", "nl")
    }
    for wrong_serial, wrong_digest in ((serial, "0" * 64), (serial + 1, digest), (0, digest)):
        refusal = r"invalid serial or digest|do not assume a baseline"
        with pytest.raises(ValueError, match=refusal):
            audit.rehearse(cat, "moscow", wrong_serial, wrong_digest)
    blog_host = view(view(view(cat["hosts"])["blog"])[audit.HOST])
    blog_host["dns"] = "external"
    with pytest.raises(ValueError, match="unreviewed ordinary name"):
        audit.rehearse(cat, "home", serial, digest)


def test_reject_unrelated_or_duplicate_records() -> None:
    """Unrelated, duplicate and renamed records never form a reviewed delta."""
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
    """Identical bytes for differing health states stay ambiguous, not unique."""
    cat = catalog()
    zone = zone_module()
    legacy = zone.render(42, home_up=True, vps_up=True, monori_health=(False, False))
    assert legacy == zone.render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(legacy.encode()).hexdigest()
    compatible = audit.rehearse(cat, "home", 42, digest)["compatibleInputStates"]
    assert int(str(compatible)) >= MIN_COMPATIBLE_STATES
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
    """A changed owner release fails the rehearsal before byte matching."""
    cat = catalog()
    docs = owner_render(owner="blog")
    ing = next(d for d in docs if d["kind"] == "Ingress")
    rules = view(entries(view(ing["spec"])["rules"])[1])
    rule = view(entries(view(rules["http"])["paths"])[0])
    rule["path"] = "/posts"
    monkeypatch.setattr(audit, "owner_render", lambda **_kwargs: docs)
    zone = zone_module()
    rendered = zone.render(42, home_up=True, vps_up=True)
    digest = hashlib.sha256(rendered.encode()).hexdigest()
    with pytest.raises(ValueError, match="blog release"):
        audit.rehearse(cat, "home", 42, digest)


@pytest.mark.parametrize("site", ["home", "nl", "moscow"])
def test_monori_delta_binds_owner_and_preserves_neighbors(site: str) -> None:
    """The monori delta binds the owner and preserves neighbor records."""
    cat = catalog()
    zone = zone_module()
    old = zone.render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(old.encode()).hexdigest()
    ip = replica_ip(cat, site)
    e = audit.rehearse(cat, site, 42, digest, record="monori")
    assert e["host"] == "monori.alchemmist.xyz"
    assert e["candidate"] == [ip]
    assert {str(item) for item in entries(e["previous"])} == {
        str(replica_ip(cat, other)) for other in ("home", "moscow")
    }
    candidate = zone.render(
        42,
        home_up=True,
        vps_up=True,
        monori_health=(True, True),
        web_answers={"monori": str(ip), "www": str(ip)},
    )
    with pytest.raises(ValueError, match="unexpected zone delta"):
        audit.delta(old, candidate, str(ip), 42, record="monori")
    monori_host = view(view(view(cat["hosts"])["monori"])["monori.alchemmist.xyz"])
    monori_host["tlsSourceName"] = "other"
    with pytest.raises(ValueError, match="unreviewed ordinary name"):
        audit.rehearse(cat, site, 42, digest, record="monori")


def test_same_summary_but_different_candidate_bytes_is_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A candidate differing only in byte order stays ambiguous."""
    cat = catalog()
    old = "monori IN A 192.0.2.1\n@ IN MX 10 mail\n"
    digest = hashlib.sha256(old.encode()).hexdigest()

    def render(
        _serial: object,
        *,
        home_up: bool = False,
        vps_up: bool = False,
        monori_health: "tuple[bool, ...]" = (False, False),
        web_answers: "dict[str, object] | None" = None,
    ) -> str:
        assert home_up in (True, False)
        assert vps_up in (True, False)
        if web_answers is None:
            return old
        owner = "monori IN A " + str(web_answers["monori"]) + "\n"
        other = "@ IN MX 10 mail\n"
        return owner + other if monori_health[1] else other + owner

    from types import SimpleNamespace

    monkeypatch.setattr(audit, "runpy", SimpleNamespace(run_path=lambda _: {"render": render}))
    with pytest.raises(ValueError, match="ambiguous candidate"):
        audit.rehearse(cat, "nl", 42, digest, record="monori")
