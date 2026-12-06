"""Pure classification of already paired, same-window TCP socket evidence.

Callers must pair the exact flow and observation window before calling. No
capture or connection is performed. Absence is not evidence of packet loss.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import cast

ENDPOINTS_PER_FLOW = 2


class Outcome(StrEnum):
    """Enumeration of the four reviewed paired-evidence outcomes."""

    MISSED_CONTROL = "missed-control"
    SYN_RECV = "syn-recv"
    MISSING_SOCKET = "missing-socket"
    OTHER_SOCKET = "other-socket"


@dataclass(frozen=True)
class PairedObservation:
    """Socket states for the target and a known control in the same window.

    An empty tuple means no matching socket was observed, not a failed capture.
    control_seen must only be true when the expected control was observed.
    """

    control_seen: object
    target_states: object


def _valid_states(states: object) -> bool:
    """Return whether states is a tuple of nonempty state-name strings."""
    if not isinstance(states, tuple):
        return False
    return all(isinstance(state, str) and state.strip() for state in states)


def classify(observation: PairedObservation) -> Outcome:
    """Describe socket evidence without inferring a network failure cause."""
    if type(observation.control_seen) is not bool:
        failure = "control_seen must be a boolean"
        raise ValueError(failure)
    if not _valid_states(observation.target_states):
        failure = "target_states must be a tuple of nonempty state names"
        raise ValueError(failure)
    if not observation.control_seen:
        return Outcome.MISSED_CONTROL
    states = cast("tuple[str, ...]", observation.target_states)
    if any(state.strip().upper() == "SYN-RECV" for state in states):
        return Outcome.SYN_RECV
    if not states:
        return Outcome.MISSING_SOCKET
    return Outcome.OTHER_SOCKET


@dataclass(frozen=True)
class SocketObservation:
    """Redacted ss-shaped row; endpoints include their numeric ports."""

    local: str
    peer: str
    state: str


def classify_rows(
    target: tuple[str, str],
    control: tuple[str, str],
    rows: tuple[SocketObservation, ...],
) -> Outcome:
    """Pair exact local/peer tuples, including source ports, offline.

    The control must be a distinct flow observed ESTAB in this supplied window.
    Unrelated rows cannot calibrate absence. Callers retain responsibility for
    supplying rows from one observation window; no time or reachability is inferred.
    """

    def valid_flow(flow: object) -> bool:
        return (
            isinstance(flow, tuple)
            and len(flow) == ENDPOINTS_PER_FLOW
            and all(isinstance(endpoint, str) and endpoint.strip() for endpoint in flow)
        )

    if not valid_flow(target) or not valid_flow(control) or target == control:
        failure = "distinct target and control endpoint tuples required"
        raise ValueError(failure)
    if not _valid_rows(rows):
        failure = "rows must be a tuple of nonempty socket observations"
        raise ValueError(failure)
    return classify(
        PairedObservation(
            any(
                (row.local, row.peer) == control and row.state.strip().upper() == "ESTAB"
                for row in rows
            ),
            tuple(row.state for row in rows if (row.local, row.peer) == target),
        )
    )


def _valid_rows(rows: object) -> bool:
    """Return whether rows is a tuple of valid socket observations."""
    if not isinstance(rows, tuple):
        return False

    def valid_row(row: object) -> bool:
        if not isinstance(row, SocketObservation):
            return False
        local: object = row.local
        peer: object = row.peer
        state: object = row.state
        return (
            isinstance(local, str)
            and bool(local.strip())
            and isinstance(peer, str)
            and bool(peer.strip())
            and isinstance(state, str)
            and bool(state.strip())
        )

    return all(valid_row(row) for row in rows)
