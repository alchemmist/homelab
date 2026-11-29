"""Synthetic decisions must not promote Git or rehearsals into outage evidence."""
import unittest

from ci.quality.public_canary_report import GATES, build_report


class CanaryReportTests(unittest.TestCase):
    def fixture(self):
        return {'synthetic': True, **{
            gate: {'status': 'pass', 'evidence': 'fixture:' + gate}
            for gate in GATES}}

    def test_complete_synthetic_success_never_authorizes_publication(self):
        report = build_report(self.fixture())
        self.assertEqual(report['decision'], 'go')
        self.assertFalse(report['publication_authorized'])
        self.assertFalse(report['live_readiness_established'])

    def test_every_class_is_independently_required(self):
        for gate in GATES:
            for replacement in (None, {}, {'status': 'pass'},
                                {'status': 'pass', 'evidence': ' '},
                                {'status': 'fail', 'evidence': 'fixture'}):
                with self.subTest(gate=gate, replacement=replacement):
                    data = self.fixture()
                    data[gate] = replacement
                    self.assertEqual(build_report(data)['decision'], 'no-go')

    def test_reject_non_synthetic_inputs(self):
        for data in (None, [], {}, {'synthetic': 1}, {'synthetic': False}):
            with self.assertRaises(ValueError):
                build_report(data)
