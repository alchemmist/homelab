from copy import deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES


def test_intact_rollback_and_uncertain_cas(tmp_path):
    root = tmp_path / "owner"
    initialize(root)
    pins = {
        s: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for s in SITES
    }
    obj = {
        "kind": "ConfigMap",
        "metadata": {
            "name": "floor",
            "namespace": "default",
            "uid": "original",
            "resourceVersion": "1",
        },
        "data": {"generation": "0"},
    }
    lost = False

    def patch(ops):
        assert [o["value"] for o in ops[:3]] == [
            "original",
            obj["metadata"]["resourceVersion"],
            obj["data"]["generation"],
        ]
        obj["data"]["generation"] = ops[3]["value"]
        obj["metadata"]["resourceVersion"] = str(
            int(obj["metadata"]["resourceVersion"]) + 1
        )
        if lost:
            raise TimeoutError
        return deepcopy(obj)

    a = ConfigMapAnchor("floor", "default", "original", lambda: deepcopy(obj), patch)
    owner = FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    owner.begin(83)
    old = (root / "floor").read_bytes()
    owner.begin(84)
    new = (root / "floor").read_bytes()
    owner.close()
    (root / "floor").write_bytes(old)
    with pytest.raises(ValueError, match="MISMATCH"):
        FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    assert (root / "floor").read_bytes() == old and obj["data"]["generation"] == "84"
    (root / "floor").write_bytes(new)
    x = FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    lost = True
    with pytest.raises(TimeoutError):
        x.begin(85)
    with pytest.raises(ValueError, match="CLOSED"):
        x.current()
    with pytest.raises(ValueError, match="MISMATCH"):
        FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    obj["metadata"]["uid"] = "replacement"
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)


def test_two_local_state_roots_no_overlapping_grants(tmp_path):
    now = [0.0]
    keys = {s: Ed25519PrivateKey.generate() for s in SITES}
    pins = {s: k.public_key().public_bytes_raw() for s, k in keys.items()}
    from tools.private_api_dns.witness_statement import statement

    class Anchor:
        floor = 0

        def check(self, f):
            if f != self.floor:
                raise ValueError("ANCHOR_FLOOR_MISMATCH")

        def advance(self, old, new):
            self.check(old)
            self.floor = new

    a = Anchor()
    r = tmp_path / "first"
    initialize(r)
    first = FencedOwner(r, pins, anchor=a, clock=lambda: now[0])
    first.begin(83)

    def votes(x, g, site):
        n = x.begin(g)
        v = {s: s == site for s in SITES}
        for w in ("home", "moscow"):
            x.record(n, w, v, keys[w].sign(statement(w, g, n, v)))
        return n

    def read(g, site):
        return lambda _, t: (f'"{g}"',) if t == "TXT" else (SITES[site],)

    now[0] = 60
    n = votes(first, 83, "home")
    assert first.commit(n, 0, read(83, "home"))
    r2 = tmp_path / "second"
    initialize(r2)
    (r2 / "floor").write_bytes((r / "floor").read_bytes())
    second = FencedOwner(r2, pins, anchor=a, clock=lambda: now[0])
    now[0] = 61
    early = votes(second, 84, "moscow")
    with pytest.raises(ValueError, match="POST_DRAIN"):
        second.commit(early, 0, read(84, "moscow"))
    assert first.current() and not second.current()
    now[0] = 120
    assert first.current() is None
    now[0] = 121
    with pytest.raises(ValueError, match="POST_DRAIN"):
        second.commit(early, 0, read(84, "moscow"))
    assert second.commit(votes(second, 84, "moscow"), 0, read(84, "moscow"))
    with pytest.raises(ValueError, match="MISMATCH"):
        first.begin(83)
    second.close()


def test_anchored_writer_requires_suspend_aware_clock(tmp_path, monkeypatch):
    from tools.private_api_dns import lease_clock

    monkeypatch.delattr(lease_clock.time, "CLOCK_BOOTTIME", raising=False)
    with pytest.raises(RuntimeError, match="SUSPEND_AWARE_CLOCK_REQUIRED"):
        FencedOwner(tmp_path / "absent", {}, anchor=object())
