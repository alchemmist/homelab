import unittest

from ci.quality.tcp_observation import Outcome, PairedObservation, classify


class TCPObservationTests(unittest.TestCase):
    def test_classification_matrix(self):
        for control, states, expected in (
            (False, (), Outcome.MISSED_CONTROL),
            (False, ("SYN-RECV",), Outcome.MISSED_CONTROL),
            (True, (), Outcome.MISSING_SOCKET),
            (True, ("ESTAB",), Outcome.OTHER_SOCKET),
            (True, ("ESTAB", " syn-recv "), Outcome.SYN_RECV),
        ):
            with self.subTest(control=control, states=states):
                self.assertEqual(classify(PairedObservation(control, states)), expected)

    def test_invalid_evidence_is_not_absence(self):
        for control, states in (("false", ()), (True, None), (True, ("",)),
                                (True, (None,)), (True, [])):
            with self.subTest(control=control, states=states):
                with self.assertRaises(ValueError):
                    classify(PairedObservation(control, states))


class PairedRowsTests(unittest.TestCase):
    def test_exact_pairing_and_calibration(self):
        from ci.quality.tcp_observation import SocketObservation, classify_rows

        target = ("server:443", "client:41000")
        control = ("server:443", "client:42000")
        good = SocketObservation(*control, "ESTAB")
        for rows, expected in (
            ((), Outcome.MISSED_CONTROL),
            ((SocketObservation(*control, "SYN-RECV"),), Outcome.MISSED_CONTROL),
            ((SocketObservation("other:443", control[1], "ESTAB"),), Outcome.MISSED_CONTROL),
            ((good,), Outcome.MISSING_SOCKET),
            ((good, SocketObservation(target[0], "client:41001", "SYN-RECV")), Outcome.MISSING_SOCKET),
            ((good, SocketObservation("other:443", target[1], "SYN-RECV")), Outcome.MISSING_SOCKET),
            ((good, SocketObservation(*target, "SYN-RECV")), Outcome.SYN_RECV),
        ):
            with self.subTest(rows=rows):
                self.assertEqual(classify_rows(target, control, rows), expected)
        with self.assertRaises(ValueError):
            classify_rows(target, target, ())
