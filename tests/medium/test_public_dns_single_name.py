import hashlib
import runpy

import pytest
import yaml

from ci.quality import public_dns_single_name as audit


def test_legacy_digest_accepts_one_owner_only() -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    serial = 42
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    old = render(serial, home_up=True, vps_up=True, monori_health=(True, False))
    digest = hashlib.sha256(old.encode()).hexdigest()
    res = audit.rehearse(cat, "moscow", serial, digest)
    assert res["candidate"] == [cat["replicas"]["moscow"]["publicIP"]] and set(res["previous"]) == {
        cat["replicas"][s]["publicIP"] for s in ("home", "nl")
    }
    for n, d in [(serial, "0" * 64), (serial + 1, digest), (0, digest)]:
        with pytest.raises(ValueError):
            audit.rehearse(cat, "moscow", n, d)
    cat["hosts"]["blog"][audit.HOST]["dns"] = "external"
    with pytest.raises(ValueError):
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
        with pytest.raises(ValueError):
            audit.delta(old, drift, "192.0.2.2", 1)


def test_preserve_order_and_do_not_infer_unique_health_from_identical_bytes() -> None:
    cat = yaml.safe_load(audit.CATALOG.read_text())
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    legacy = render(42, home_up=True, vps_up=True, monori_health=(False, False))
    assert legacy == render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(legacy.encode()).hexdigest()
    assert audit.rehearse(cat, "home", 42, digest)["compatibleInputStates"] >= 2
    with pytest.raises(ValueError):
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
    ing["spec"]["rules"][1]["http"]["paths"][0]["path"] = "/posts"
    monkeypatch.setattr(audit, "owner_render", lambda *, owner: docs)
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    digest = hashlib.sha256(render(42, home_up=True, vps_up=True).encode()).hexdigest()
    with pytest.raises(ValueError, match="blog release"):
        audit.rehearse(cat, "home", 42, digest)


@pytest.mark.parametrize("site", ["home", "nl", "moscow"])
def test_monori_delta_binds_owner_and_preserves_neighbors(site):
    cat = yaml.safe_load(audit.CATALOG.read_text())
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    old = render(42, home_up=True, vps_up=True, monori_health=(True, True))
    digest = hashlib.sha256(old.encode()).hexdigest()
    ip = cat["replicas"][site]["publicIP"]
    e = audit.rehearse(cat, site, 42, digest, record="monori")
    assert (
        e["host"] == "monori.alchemmist.xyz"
        and e["candidate"] == [ip]
        and set(e["previous"]) == {cat["replicas"][s]["publicIP"] for s in ("home", "moscow")}
    )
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


def test_same_summary_but_different_candidate_bytes_is_ambiguous(monkeypatch):
    from types import SimpleNamespace

    cat = yaml.safe_load(audit.CATALOG.read_text())
    old = "monori IN A 192.0.2.1\n@ IN MX 10 mail\n"
    digest = hashlib.sha256(old.encode()).hexdigest()

    def render(serial, *, home_up, vps_up, monori_health, web_answers=None):
        if web_answers is None:
            return old
        owner = "monori IN A " + web_answers["monori"] + "\n"
        other = "@ IN MX 10 mail\n"
        return owner + other if monori_health[1] else other + owner

    monkeypatch.setattr(audit, "runpy", SimpleNamespace(run_path=lambda _: {"render": render}))
    with pytest.raises(ValueError, match="ambiguous candidate"):
        audit.rehearse(cat, "nl", 42, digest, record="monori")
