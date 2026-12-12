"""Renewal owner fencing against the generation anchor under rollback and CAS faults."""

from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from tools.private_api_dns.fenced_owner import _Anchor
    from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES


def test_intact_rollback_and_uncertain_cas(tmp_path: Path) -> None:
    root = tmp_path / "owner"
    initialize(root)
    pins = {s: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for s in SITES}
    obj: dict[str, object] = {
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

    def patch(ops: "list[dict[str, str]]") -> "Mapping[str, object]":
        metadata = cast("dict[str, object]", obj["metadata"])
        data = cast("dict[str, str]", obj["data"])
        assert [o["value"] for o in ops[:3]] == [
            "original",
            metadata["resourceVersion"],
            data["generation"],
        ]
        data["generation"] = ops[3]["value"]
        metadata["resourceVersion"] = str(int(cast("str", metadata["resourceVersion"])) + 1)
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
    assert (root / "floor").read_bytes() == old
    assert cast("dict[str, str]", obj["data"])["generation"] == "84"
    (root / "floor").write_bytes(new)
    x = FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    lost = True
    with pytest.raises(TimeoutError):
        x.begin(85)
    with pytest.raises(ValueError, match="CLOSED"):
        x.current()
    with pytest.raises(ValueError, match="MISMATCH"):
        FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)
    cast("dict[str, object]", obj["metadata"])["uid"] = "replacement"
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        FencedOwner(root, pins, anchor=a, clock=lambda: 0.0)


def test_two_local_state_roots_no_overlapping_grants(tmp_path: Path) -> None:
    now = [0.0]
    keys = {s: Ed25519PrivateKey.generate() for s in SITES}
    pins = {s: k.public_key().public_bytes_raw() for s, k in keys.items()}
    from tools.private_api_dns.witness_statement import statement

    class Anchor:
        floor = 0

        def check(self, f: int) -> None:
            if f != self.floor:
                msg = "ANCHOR_FLOOR_MISMATCH"
                raise ValueError(msg)

        def advance(self, old: int, new: int) -> None:
            self.check(old)
            self.floor = new

    a = Anchor()
    r = tmp_path / "first"
    initialize(r)
    first = FencedOwner(r, pins, anchor=a, clock=lambda: now[0])
    first.begin(83)

    def votes(x: "FencedOwner", g: int, site: str) -> str:
        n = x.begin(g)
        v = {s: s == site for s in SITES}
        for w in ("home", "moscow"):
            x.record(n, w, v, keys[w].sign(statement(w, g, n, v)))
        return n

    def read(g: int, site: str) -> "Callable[[object, str], tuple[str, ...]]":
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
    assert first.current() is not None
    assert second.current() is None
    now[0] = 120
    assert first.current() is None
    now[0] = 121
    with pytest.raises(ValueError, match="POST_DRAIN"):
        second.commit(early, 0, read(84, "moscow"))
    assert second.commit(votes(second, 84, "moscow"), 0, read(84, "moscow"))
    with pytest.raises(ValueError, match="MISMATCH"):
        first.begin(83)
    second.close()


@pytest.mark.parametrize("anchor", [None, object()])
def test_writer_requires_suspend_aware_clock_before_state_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, anchor: object
) -> None:
    import time

    monkeypatch.delattr(time, "CLOCK_BOOTTIME", raising=False)
    with pytest.raises(RuntimeError, match="SUSPEND_AWARE_CLOCK_REQUIRED"):
        FencedOwner(tmp_path / "absent", {}, anchor=cast("_Anchor | None", anchor))


@pytest.mark.parametrize("fault", ["advanced", "timeout", "expired"])
def test_anchor_validation_after_stage(tmp_path: Path, fault: str) -> None:
    from tools.private_api_dns.witness_statement import statement

    now = [0.0]
    finished: list[bool] = []

    class Anchor:
        floor = 0

        def advance(self, old: int, new: int) -> None:
            assert old == self.floor
            self.floor = new

        def check(self, generation: int) -> None:
            if finished and fault == "timeout":
                raise TimeoutError
            if finished and fault == "expired":
                now[0] = 120
            if self.floor != generation:
                msg = "ANCHOR_FLOOR_MISMATCH"
                raise ValueError(msg)

    anchor = Anchor()
    root = tmp_path / "owner"
    initialize(root)
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    owner = FencedOwner(root, pins, clock=lambda: now[0], anchor=anchor)
    try:
        owner.begin(83)
        now[0] = 60
        n = owner.begin(83)
        ready = {s: s == "home" for s in SITES}
        for w in ("home", "moscow"):
            owner.record(n, w, ready, keys[w].sign(statement(w, 83, n, ready)))
        seen: list[str] = []

        def stage(_: object, kind: str) -> "tuple[str, ...]":
            seen.append(kind)
            if seen == ["TXT", "A", "TXT"]:
                finished.append(True)
                if fault == "advanced":
                    anchor.advance(83, 84)
            return ('"83"',) if kind == "TXT" else (SITES["home"],)

        error, message = {
            "advanced": (ValueError, "MISMATCH"),
            "timeout": (TimeoutError, None),
            "expired": (ValueError, "EXPIRED_DURING_VALIDATION"),
        }[fault]
        with pytest.raises(error, match=message):
            owner.commit(n, 0, stage)
        if fault == "expired":
            assert owner.current() is None
        else:
            with pytest.raises(ValueError, match="OWNER_CLOSED"):
                owner.current()
    finally:
        owner.close()
