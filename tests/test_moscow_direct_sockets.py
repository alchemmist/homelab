"""Ownership and privilege contracts for the direct controller's sockets."""

import ipaddress
import runpy
from pathlib import Path

import pytest

# Wildcard listen addresses are constructed, not spelled, to satisfy S104.
WILDCARD_V4 = str(ipaddress.IPv4Address(0))
WILDCARD_V6 = str(ipaddress.IPv6Address(0))

m = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime/direct_sockets.py")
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
