"""Offline VPN payload gate regressions; no traffic generation."""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "vpn_payload", Path(__file__).resolve().parents[2] / "scripts/check-vpn-payload-observations.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def observations():
    profiles = [{"id": n, "transport": t} for n, t in MODULE.reviewed_profiles().items()]
    return {"profiles": profiles, **{phase: [
        {"profile": p["id"], "transport": p["transport"], "via_vpn": True,
         "payload_sent_bytes": 12, "payload_received_bytes": 12,
         "response_verified": True} for p in profiles
    ] for phase in ("before", "after")}}


def test_complete():
    MODULE.validate(observations())


@pytest.mark.parametrize("phase", ["before", "after"])
@pytest.mark.parametrize("transport", [0, 1])
@pytest.mark.parametrize("field,value", [
    ("payload_sent_bytes", 0), ("payload_received_bytes", 0),
    ("payload_received_bytes", True), ("response_verified", False),
    ("via_vpn", False), ("transport", "other"),
])
def test_payload_required(phase, transport, field, value):
    data = observations()
    data[phase][transport][field] = value
    data[phase][transport]["handshake_success"] = True
    with pytest.raises(ValueError):
        MODULE.validate(data)


@pytest.mark.parametrize("phase", ["before", "after"])
def test_missing_or_duplicate(phase):
    data = observations()
    data[phase][1] = data[phase][0]
    with pytest.raises(ValueError):
        MODULE.validate(data)
    data[phase].pop()
    with pytest.raises(ValueError):
        MODULE.validate(data)


def test_handshake_only():
    data = observations()
    data["after"] = [{"profile": t, "transport": t, "handshake_success": True}
                     for t in ("tcp", "udp")]
    with pytest.raises(ValueError):
        MODULE.validate(data)


@pytest.mark.parametrize("size", [0, 1])
def test_self_declared_subset(size):
    data = observations()
    for key in ("profiles", "before", "after"):
        data[key] = data[key][:size]
    with pytest.raises(ValueError):
        MODULE.validate(data)


@pytest.mark.parametrize("value", [True, False, 1.5, "12", None, -1])
@pytest.mark.parametrize("field", ["payload_sent_bytes", "payload_received_bytes"])
@pytest.mark.parametrize("phase", ["before", "after"])
def test_count_types(value, field, phase):
    data = observations()
    data[phase][0][field] = value
    with pytest.raises(ValueError):
        MODULE.validate(data)
