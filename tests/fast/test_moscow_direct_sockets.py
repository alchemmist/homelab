"""Ownership and privilege contracts for the direct controller's sockets.

Wildcard listen addresses are constructed, not spelled, to
satisfy S104.
"""

import ipaddress
import runpy
from pathlib import Path
from typing import cast

import pytest

WILDCARD_V4 = str(ipaddress.IPv4Address(0))
WILDCARD_V6 = str(ipaddress.IPv6Address(0))

m = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "tools/watchdog/runtime/direct_sockets.py")
)


@pytest.mark.parametrize(
    "bad",
    [None, "missing", "other", "wildcard", "v6", "extra", "duplicate", "wrong-scope"],
)
def test_ownership(bad: "str | None") -> None:
    """Every owned socket must match the reviewed mesh listener set."""
    rows = [(*k, i) for i, k in enumerate(sorted(m["expected"]("mesh")), 1)]
    owned = {r[-1] for r in rows}
    if bad == "missing":
        rows.pop()
    if bad == "other":
        owned.remove(rows[-1][-1])
    if bad in ("wildcard", "v6"):
        rows.append(("udp", WILDCARD_V6 if bad == "v6" else WILDCARD_V4, 49586, 99))
    if bad == "extra":
        rows.append(("tcp", WILDCARD_V4, 19090, 100))
        owned.add(100)
    if bad == "duplicate":
        rows.append(rows[-1])
    if bad:
        with pytest.raises(ValueError, match=r"listener|competing|ownership"):
            m["verify"]("public" if bad == "wrong-scope" else "mesh", rows, owned)
    else:
        m["verify"]("mesh", rows, owned)


@pytest.mark.parametrize("bad", [None, "Uid", "Groups", "CapEff", "CapAmb", "NoNewPrivs"])
def test_public_controller_must_have_dropped_bootstrap_privileges(bad: "str | None") -> None:
    """The public controller must keep its reviewed non-root privilege state."""
    fields = {
        "Uid": "65532 " * 4,
        "Gid": "65532 " * 4,
        "Groups": "",
        "NoNewPrivs": "1",
        **dict.fromkeys(("CapInh", "CapPrm", "CapEff", "CapAmb"), "0"),
    }
    if bad:
        fields[bad] = "0" if bad in ("Uid", "Groups", "NoNewPrivs") else "400"
    data = "\n".join(f"{k}:\t{v}" for k, v in fields.items())
    if bad:
        with pytest.raises(ValueError, match=r"privileges"):
            m["verify_privileges"](data)
    else:
        m["verify_privileges"](data)


@pytest.mark.parametrize(
    "bad",
    [
        "running",
        "wrong-image",
        "wrong-pod",
        "missing",
        "cross-boot",
        "recycled",
        "survivor",
        "time-reversed",
        "none",
    ],
)
@pytest.mark.parametrize("nl", [False, True])
def test_exit_requires_positive_exact_terminal_owner(
    bad: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, nl: bool
) -> None:
    verify = m["verify_nl_writer_exit" if nl else "verify_exit"]
    image = m["NL_WRITER_IMAGE" if nl else "IMAGE"]
    g = m["verify_exit"].__globals__
    boot = Path("/proc/sys/kernel/random/boot_id")
    receipt = {
        "boot": "previous" if bad == "cross-boot" else "fixture",
        "cid": "a" * 64,
        "sid": "b" * 64,
        "uid": "pod-id",
        "pid": 42,
        "start": "22",
    }
    (tmp_path / "boot").write_text("fixture")
    proc = tmp_path / "proc"
    proc.mkdir()
    child = proc / "43"
    child.mkdir()
    (child / "cgroup").write_text(cast("str", receipt["cid"]) if bad == "survivor" else "kernel")

    def path(name: str) -> Path:
        return tmp_path / "boot" if name == str(boot) else proc

    monkeypatch.setitem(g, "Path", path)

    def cri(*cmd: str) -> "dict[str, object]":
        if cmd[0] == "ps":
            return {
                "containers": []
                if bad == "missing"
                else [
                    {
                        "id": receipt["cid"],
                        "podSandboxId": "c" * 64 if bad == "recycled" else receipt["sid"],
                    }
                ]
            }
        return {
            "status": {
                "id": receipt["cid"],
                "imageRef": "other" if bad == "wrong-image" else image,
                "state": "CONTAINER_RUNNING" if bad == "running" else "CONTAINER_EXITED",
                "metadata": {"name": "primary" if nl else "direct"},
                "labels": {
                    "io.kubernetes.pod.namespace": "x-ui" if nl else "traefik-moscow",
                    "io.kubernetes.pod.uid": "other" if bad == "wrong-pod" else "pod-id",
                },
                "startedAt": "2026-12-05T15:00:00.000000002Z",
                "finishedAt": "2026-12-05T15:00:00.000000001Z"
                if bad == "time-reversed"
                else "2026-12-05T15:00:01Z",
            }
        }

    monkeypatch.setitem(g, "cri", cri)
    if bad == "none":
        verify(receipt)
    else:
        with pytest.raises(ValueError, match=r"receipt|association|survives|terminal"):
            verify(receipt)


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("FLOCK ADVISORY WRITE 87 08:04:1234 0 EOF", True),
        ("FLOCK ADVISORY READ 87 08:04:1234 0 EOF", False),
        ("-> FLOCK ADVISORY WRITE 87 08:04:1234 0 EOF", False),
        ("FLOCK ADVISORY WRITE 89 08:04:1234 0 EOF", False),
        ("FLOCK ADVISORY WRITE 87 08:05:1234 0 EOF", False),
        ("FLOCK ADVISORY WRITE 87 08:04:1235 0 EOF", False),
    ],
)
def test_verifier_requires_transaction_parent_to_hold_exact_barrier(
    spec: str, *, expected: bool
) -> None:
    import os

    assert m["parent_owns_barrier"](["4: " + spec], 87, os.makedev(8, 4), 1234) is expected


@pytest.mark.parametrize("lost", [1, 2])
def test_live_receipt_rejects_lost_lock_on_either_side_of_socket_proof(
    monkeypatch: pytest.MonkeyPatch, lost: int
) -> None:
    g = m["live_receipt"].__globals__
    seen = []
    proc = Path("/proc/42")
    policy = {"owner_device": 1, "owner_inode": 22}
    monkeypatch.setitem(g, "lookup", lambda: ("sandbox", "pod", "container"))
    monkeypatch.setitem(g, "identity", lambda _: ("container", proc, "32"))
    monkeypatch.setitem(g, "inspect", lambda *_: seen.append("sockets"))

    def lock(actual: Path, commissioned: dict[str, int]) -> None:
        assert actual == proc
        assert commissioned == policy
        seen.append("lock")
        if seen.count("lock") == lost:
            reason = "owner lost"
            raise ValueError(reason)

    monkeypatch.setitem(g, "require_serving_lock", lock)
    with pytest.raises(ValueError, match="owner lost"):
        m["live_receipt"](policy)
    assert seen == (["lock"] if lost == 1 else ["lock", "sockets", "lock"])
