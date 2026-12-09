"""Fail closed unless an independent observer renews an affirmative health lease."""
import json
from pathlib import Path
import time


class HealthLease:
    def __init__(self, path, run_id, *, clock=time.time, max_age=10):
        if not run_id or not 0 < max_age <= 10:
            raise ValueError('invalid lease configuration')
        self.path = Path(path)
        self.run_id = run_id
        self.clock = clock
        self.max_age = max_age

    def __call__(self):
        try:
            lease = json.loads(self.path.read_bytes())
            age = self.clock() - lease['observed_at']
            return (lease['run_id'] == self.run_id and lease['healthy'] is True
                    and 0 <= age < self.max_age)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return False
