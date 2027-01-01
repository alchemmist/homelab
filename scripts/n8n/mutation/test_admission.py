"""Verify memory admission independently of host load."""

import time
import unittest
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

if TYPE_CHECKING:
    from scripts.n8n.mutation import admission as a
else:
    import admission as a


class Admission(unittest.TestCase):
    """Check both the native limit and changing memory pressure."""

    def test_budget(self) -> None:
        """Both host and service pressure reduce the ceiling."""
        if [a.budget(n, 900) for n in (4096, 3584, 3072, 2500, 1700, 1100)] != [8, 6, 4, 2, 1, 0]:
            self.fail("Unexpected admission decision")
        if [a.budget(5000, n) for n in (900, 1450, 1575, 1800, 2100, 2400)] != [8, 6, 4, 2, 1, 0]:
            self.fail("Unexpected admission decision")

    def test_gate(self) -> None:
        """Slow recovery, immediate drain, no empty queue waits in mutmut."""
        runner = Mock()
        runner.pending_count.return_value = 1
        runner.has_capacity.return_value = True
        with (
            patch.object(time, "monotonic", return_value=0) as clock,
            patch.object(a, "sample", return_value=4) as sample,
            patch.object(time, "sleep") as sleep,
        ):
            gate = a.Gate(runner)
            if gate():
                self.fail("Unexpected admission decision")
            clock.return_value = 31
            if not gate():
                self.fail("Unexpected admission decision")
            runner.has_capacity.return_value = False
            if gate():
                self.fail("Unexpected admission decision")
            runner.has_capacity.return_value = True
            sample.return_value = 0
            if gate():
                self.fail("Unexpected admission decision")
            sleep.assert_not_called()
            runner.pending_count.return_value = 0
            sample.side_effect = [0, 2]
            clock.side_effect = [32, 65]
            if not gate():
                self.fail("Unexpected admission decision")
            sleep.assert_called_once_with(5)
