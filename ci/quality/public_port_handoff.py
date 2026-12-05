"""Offline acceptance of supplied public socket evidence, not a host inspection.

Collectors must supply an authoritative complete snapshot, preserving competing
identities before constructing sets. A mapping cannot recover overwritten rows.
"""

TCP = frozenset({80, 443, 32053, 32083, 32084})
UDP = frozenset({443, 32085, 32086})
PORTS = frozenset({("tcp", port) for port in TCP} | {("udp", port) for port in UDP})


TUPLE_LENGTH = 2
MIN_SOCKET_PORT = 1
MAX_SOCKET_PORT = 65535


def _identity(value: object) -> bool:
    return type(value) is str and bool(value) and value == value.strip()


def require_owner(snapshot: dict[tuple[str, int], frozenset[str]], expected: str | None) -> None:
    """Check exact identities on all required sockets in authoritative evidence.

    This stateless check does not establish transfer ordering or host readiness.
    Missing observations are never evidence that a socket is free. Extra valid
    sockets may be present, but malformed evidence anywhere is rejected.
    """
    if expected is not None and not _identity(expected):
        invalid_identity = "Invalid owner identity"
        raise ValueError(invalid_identity)
    if type(snapshot) is not dict:
        not_a_mapping = "Expected a socket snapshot mapping"
        raise ValueError(not_a_mapping)
    for key, owners in snapshot.items():
        if (
            type(key) is not tuple
            or len(key) != TUPLE_LENGTH
            or type(key[0]) is not str
            or key[0] not in {"tcp", "udp"}
            or type(key[1]) is not int
            or not MIN_SOCKET_PORT <= key[1] <= MAX_SOCKET_PORT
        ):
            invalid_socket = "Invalid socket tuple"
            raise ValueError(invalid_socket)
        if type(owners) is not frozenset or any(not _identity(owner) for owner in owners):
            invalid_owners = "Invalid owner evidence"
            raise ValueError(invalid_owners)
    if not snapshot.keys() >= PORTS:
        incomplete = "Incomplete public socket snapshot"
        raise ValueError(incomplete)
    wanted = frozenset() if expected is None else frozenset({expected})
    if any(snapshot[key] != wanted for key in PORTS):
        not_exclusive = "Public socket ownership is not exclusive and complete"
        raise ValueError(not_exclusive)


class Handoff:
    """Validate observed owner/free/owner phases; no operational authorization."""

    def __init__(self, previous: str, target: str) -> None:
        """Accept only two distinct exact owner identities for staged evidence."""
        if not _identity(previous) or not _identity(target) or previous == target:
            indistinct_owners = "Distinct exact owner identities required"
            raise ValueError(indistinct_owners)
        self._phases = (previous, None, target, None, previous)
        self._index = 0

    def observe(
        self, snapshot: dict[tuple[str, int], frozenset[str]], expected: str | None
    ) -> None:
        """Accept the next phase only; each observation is authoritative evidence."""
        if self._index >= len(self._phases) or expected != self._phases[self._index]:
            out_of_order = "Out-of-order handoff evidence"
            raise ValueError(out_of_order)
        require_owner(snapshot, expected)
        self._index += 1
