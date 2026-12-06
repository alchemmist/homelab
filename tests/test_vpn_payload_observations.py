"""Offline VPN payload gate regressions; no traffic generation."""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "vpn_payload",
    Path(__file__).resolve().parents[1] / "scripts/check-vpn-payload-observations.py",
)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

PHASES = ("before", "after")
PAYLOAD_FIELDS = ("payload_sent_bytes", "payload_received_bytes")
PAYLOAD_REFUSALS = "verified VPN payload required|payload byte counts required|transport mismatch"


def view(payload: object) -> dict[str, object]:
    """Narrow an observation row mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a JSON object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def entries(payload: object) -> list[object]:
    """Narrow a phase's observation list before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected a JSON array, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def rows(payload: object) -> list[dict[str, object]]:
    """Narrow a phase's observation list before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected a JSON array, got {type(payload).__name__}"
        raise TypeError(msg)
    return [view(item) for item in payload]


def observations() -> dict[str, object]:
    """Build a complete payload-observation document for every reviewed listener."""
    profiles: list[dict[str, object]] = [
        {"id": name, "transport": transport}
        for name, transport in MODULE.reviewed_profiles().items()
    ]
    result: dict[str, object] = {
        "profiles": profiles,
    }
    for phase in PHASES:
        result[phase] = [
            {
                "profile": profile["id"],
                "transport": profile["transport"],
                "via_vpn": True,
                "payload_sent_bytes": 12,
                "payload_received_bytes": 12,
                "response_verified": True,
            }
            for profile in profiles
        ]
    return result


def test_complete() -> None:
    """A fully populated document from every reviewed listener passes."""
    MODULE.validate(observations())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("payload_sent_bytes", 0),
        ("payload_received_bytes", 0),
        ("payload_received_bytes", True),
        ("response_verified", False),
        ("via_vpn", False),
        ("transport", "other"),
    ],
)
@pytest.mark.parametrize("transport", [0, 1])
@pytest.mark.parametrize("phase", PHASES)
def test_payload_required(phase: str, transport: int, field: str, value: object) -> None:
    """Every payload observation short of the gate's bar is refused."""
    data = observations()
    row = rows(data[phase])[transport]
    row[field] = value
    row["handshake_success"] = True
    with pytest.raises(ValueError, match=PAYLOAD_REFUSALS):
        MODULE.validate(data)


@pytest.mark.parametrize("phase", PHASES)
def test_missing_or_duplicate(phase: str) -> None:
    """Duplicate and missing observations never reach acceptance."""
    data = observations()
    phase_rows = entries(data[phase])
    phase_rows[1] = view(phase_rows[0])
    with pytest.raises(ValueError, match="unknown or duplicate profile"):
        MODULE.validate(data)
    phase_rows.pop()
    with pytest.raises(ValueError, match="incomplete observations"):
        MODULE.validate(data)


def test_handshake_only() -> None:
    """Handshake success without payload evidence is refused."""
    data = observations()
    data["after"] = [
        {"profile": transport, "transport": transport, "handshake_success": True}
        for transport in ("tcp", "udp")
    ]
    refusal = r"incomplete observations|unknown or duplicate profile"
    with pytest.raises(ValueError, match=refusal):
        MODULE.validate(data)


@pytest.mark.parametrize("size", [0, 1])
def test_self_declared_subset(size: int) -> None:
    """A subset of the reviewed inventory cannot declare itself complete."""
    data = observations()
    data["profiles"] = entries(data["profiles"])[:size]
    for phase in PHASES:
        data[phase] = entries(data[phase])[:size]
    refusal = r"profiles must match reviewed transit listener inventory|profiles must be nonempty"
    with pytest.raises(ValueError, match=refusal):
        MODULE.validate(data)


@pytest.mark.parametrize("value", [True, False, 1.5, "12", None, -1])
@pytest.mark.parametrize("field", PAYLOAD_FIELDS)
@pytest.mark.parametrize("phase", PHASES)
def test_count_types(value: object, field: str, phase: str) -> None:
    """Payload byte counts must be positive integers, nothing else."""
    data = observations()
    rows(data[phase])[0][field] = value
    with pytest.raises(ValueError, match="payload byte counts required"):
        MODULE.validate(data)
