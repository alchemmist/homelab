"""Pure classification of already paired, same-window TCP socket evidence.

Callers must pair the exact flow and observation window before calling. No
capture or connection is performed. Absence is not evidence of packet loss.
"""
from dataclasses import dataclass
from enum import Enum


class Outcome(str, Enum):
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
    control_seen: bool
    target_states: tuple[str, ...]


def classify(observation: PairedObservation) -> Outcome:
    """Describe socket evidence without inferring a network failure cause."""
    if type(observation.control_seen) is not bool:
        raise ValueError("control_seen must be a boolean")
    if not isinstance(observation.target_states, tuple) or any(
        not isinstance(state, str) or not state.strip()
        for state in observation.target_states
    ):
        raise ValueError("target_states must be a tuple of nonempty state names")
    if not observation.control_seen:
        return Outcome.MISSED_CONTROL
    if any(state.strip().upper() == "SYN-RECV" for state in observation.target_states):
        return Outcome.SYN_RECV
    if not observation.target_states:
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
    def valid_flow(flow):
        return (isinstance(flow, tuple) and len(flow) == 2
                and all(isinstance(endpoint, str) and endpoint.strip()
                        for endpoint in flow))

    if not valid_flow(target) or not valid_flow(control) or target == control:
        raise ValueError("distinct target and control endpoint tuples required")
    if not isinstance(rows, tuple) or any(
        not isinstance(row, SocketObservation)
        or not valid_flow((row.local, row.peer))
        or not isinstance(row.state, str) or not row.state.strip()
        for row in rows
    ):
        raise ValueError("rows must be a tuple of nonempty socket observations")
    return classify(PairedObservation(
        any((row.local, row.peer) == control and row.state.strip().upper() == "ESTAB"
            for row in rows),
        tuple(row.state for row in rows if (row.local, row.peer) == target),
    ))
