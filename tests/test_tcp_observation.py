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
