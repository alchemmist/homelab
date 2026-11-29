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
