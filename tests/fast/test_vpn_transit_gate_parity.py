"""The Ansible witness copies of the VPN transit gate must match tools/watchdog.

`tools/watchdog` is the canonical standalone distribution; the copies
under `ansible/files/vpn-transit-gate/` are compatibility paths loaded
directly by the failover witness tests. They are not independent
implementations, so a one-sided edit must fail offline instead of
silently testing a stale witness.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PAIRS = (
    ("ansible/files/vpn-transit-gate/main.go", "tools/watchdog/gate/main.go"),
    (
        "ansible/files/vpn-transit-gate/transition-lock-v2.py",
        "tools/watchdog/runtime/coordinator.py",
    ),
)


def test_ansible_gate_copies_match_tools_watchdog() -> None:
    """Each Ansible compatibility copy is byte-identical to its canonical source."""
    for ansible_copy, canonical in PAIRS:
        assert (ROOT / ansible_copy).read_bytes() == (ROOT / canonical).read_bytes(), (
            ansible_copy,
            canonical,
        )
