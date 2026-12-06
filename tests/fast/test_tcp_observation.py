"""Coverage matrix for the pure TCP observation classification helpers."""

import unittest

import pytest

from ci.quality.tcp_observation import (
    Outcome,
    PairedObservation,
    SocketObservation,
    classify,
    classify_rows,
)

INVALID_EVIDENCE_PATTERN = (
    r"^control_seen must be a boolean$"
    r"|^target_states must be a tuple of nonempty state names$"
)
DISTINCT_ENDPOINTS_PATTERN = r"^distinct target and control endpoint tuples required$"


class TCPObservationTests(unittest.TestCase):
    """Check the paired classification matrix over multiple input shapes."""

    def test_classification_matrix(self) -> None:
        """Classify control/target socket evidence per the documented rules."""
        for control, states, expected in (
            (False, (), Outcome.MISSED_CONTROL),
            (False, ("SYN-RECV",), Outcome.MISSED_CONTROL),
            (True, (), Outcome.MISSING_SOCKET),
            (True, ("ESTAB",), Outcome.OTHER_SOCKET),
            (True, ("ESTAB", " syn-recv "), Outcome.SYN_RECV),
        ):
            with self.subTest(control=control, states=states):
                assert classify(PairedObservation(control, states)) == expected

    def test_invalid_evidence_is_not_absence(self) -> None:
        """Treat invalid paired evidence as refusals, not absence."""
        for control, states in (("false", ()), (True, None), (True, ("",)), (True, (None,))):
            with (
                self.subTest(control=control, states=states),
                pytest.raises(ValueError, match=INVALID_EVIDENCE_PATTERN),
            ):
                classify(PairedObservation(control, states))


class PairedRowsTests(unittest.TestCase):
    """Check exact pairing and calibration of raw socket rows."""

    def test_exact_pairing_and_calibration(self) -> None:
        """Pair rows only on the reviewed keys and refuse drifting filters."""
        target = ("server:443", "client:41000")
        control = ("server:443", "client:42000")
        good = SocketObservation(*control, "ESTAB")
        for rows, expected in (
            ((), Outcome.MISSED_CONTROL),
            ((SocketObservation(*control, "SYN-RECV"),), Outcome.MISSED_CONTROL),
            ((SocketObservation("other:443", control[1], "ESTAB"),), Outcome.MISSED_CONTROL),
            ((good,), Outcome.MISSING_SOCKET),
            (
                (good, SocketObservation(target[0], "client:41001", "SYN-RECV")),
                Outcome.MISSING_SOCKET,
            ),
            ((good, SocketObservation("other:443", target[1], "SYN-RECV")), Outcome.MISSING_SOCKET),
            ((good, SocketObservation(*target, "SYN-RECV")), Outcome.SYN_RECV),
        ):
            with self.subTest(rows=rows):
                assert classify_rows(target, control, rows) == expected
        with pytest.raises(ValueError, match=DISTINCT_ENDPOINTS_PATTERN):
            classify_rows(target, target, ())
