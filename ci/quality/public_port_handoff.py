"""Offline acceptance of supplied public socket evidence, not a host inspection.

Collectors must supply an authoritative complete snapshot, preserving competing
identities before constructing sets. A mapping cannot recover overwritten rows.
"""

TCP = frozenset({80, 443, 32053, 32083, 32084})
UDP = frozenset({443, 32085, 32086})
PORTS = frozenset({("tcp", port) for port in TCP} | {("udp", port) for port in UDP})


def _identity(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def require_owner(
    snapshot: dict[tuple[str, int], frozenset[str]], expected: str | None
) -> None:
    """Check exact identities on all required sockets in authoritative evidence.

    This stateless check does not establish transfer ordering or host readiness.
    Missing observations are never evidence that a socket is free. Extra valid
    sockets may be present, but malformed evidence anywhere is rejected.
    """
    if expected is not None and not _identity(expected):
        raise ValueError("Invalid owner identity")
    if type(snapshot) is not dict:
        raise ValueError("Expected a socket snapshot mapping")
    for key, owners in snapshot.items():
        if (type(key) is not tuple or len(key) != 2
                or type(key[0]) is not str or key[0] not in {"tcp", "udp"}
                or type(key[1]) is not int or not 1 <= key[1] <= 65535):
            raise ValueError("Invalid socket tuple")
        if type(owners) is not frozenset or any(not _identity(owner) for owner in owners):
            raise ValueError("Invalid owner evidence")
    if not snapshot.keys() >= PORTS:
        raise ValueError("Incomplete public socket snapshot")
    wanted = frozenset() if expected is None else frozenset({expected})
    if any(snapshot[key] != wanted for key in PORTS):
        raise ValueError("Public socket ownership is not exclusive and complete")


class Handoff:
    """Validate observed owner/free/owner phases; no operational authorization."""

    def __init__(self, previous: str, target: str):
        if not _identity(previous) or not _identity(target) or previous == target:
            raise ValueError("Distinct exact owner identities required")
        self._phases = (previous, None, target, None, previous)
        self._index = 0

    def observe(self, snapshot, expected):
        if self._index >= len(self._phases) or expected != self._phases[self._index]:
            raise ValueError("Out-of-order handoff evidence")
        require_owner(snapshot, expected)
        self._index += 1
