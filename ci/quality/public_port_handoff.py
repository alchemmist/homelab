"""Offline, fail-closed acceptance of a complete public socket-owner snapshot."""

TCP = frozenset({80, 443, 32053, 32083, 32084})
UDP = frozenset({443, 32085, 32086})
PORTS = frozenset({("tcp", port) for port in TCP} | {("udp", port) for port in UDP})


def require_owner(
    snapshot: dict[tuple[str, int], frozenset[str]], expected: str | None
) -> None:
    """Require all exact sockets free, or exclusively owned by one expected owner.

    Call with None before transfer in either direction, then with the new owner
    after binding. Missing observations are not evidence of a free socket.
    This validates supplied evidence only; it does not inspect or alter a host.
    """
    if not PORTS <= snapshot.keys():
        raise ValueError("Incomplete public socket snapshot")
    wanted = frozenset() if expected is None else frozenset({expected})
    if expected == "":
        raise ValueError("Empty owner identity")
    if any(snapshot[key] != wanted for key in PORTS):
        raise ValueError("Public socket ownership is not exclusive and complete")
