"""In-memory, single-presentation age/replay rehearsal. Not a serving component.

The verifier is trusted to actually complete a fresh authoritative scan after
begin(). A nonce is correlation, not authentication or proof of freshness.
Never serialize this object's state or treat a cached report as a new scan.
"""

import secrets
import time
from threading import Lock
from typing import cast


class SolverLease:
    """One slot per independently approved Host/path; never store response bodies."""

    def __init__(self, window_ns: int) -> None:
        """Store the positive age budget and initialise empty lease slots."""
        if type(window_ns) is not int or window_ns <= 0:
            msg = "positive fixture age budget required"
            raise ValueError(msg)
        self._window = window_ns
        self._lock = Lock()
        self._pending: tuple[str, int] | None = None
        self._current: tuple[str, str, int] | None = None

    def begin(self) -> str:
        """Start one observation round, superseding any previous outstanding one."""
        with self._lock:
            ticket = secrets.token_hex(32)
            self._pending = (ticket, time.monotonic_ns() + self._window)
            return ticket

    def complete(self, ticket: str, uid: str | None) -> bool:
        """None means confirmed absence/denial, not read failure. No age on receipt."""
        probe = cast("object", uid)
        with self._lock:
            if self._pending is None or self._pending[0] != ticket:
                return False
            _, deadline = self._pending
            self._pending = None
            self._current = None
            if time.monotonic_ns() >= deadline or uid is None:
                return False
            if not isinstance(probe, str) or not uid:
                msg = "invalid confirmed Challenge UID"
                raise ValueError(msg)
            self._current = (ticket, uid, deadline)
            return True

    def abort(self, ticket: str) -> None:
        """Reject an interrupted read before it can grant, revoke or extend a lease."""
        with self._lock:
            if self._pending is not None and self._pending[0] == ticket:
                self._pending = None

    def witness(self, uid: str) -> str | None:
        """Check at admission; recheck the same witness immediately before writing.

        Observed expiry is terminal for outstanding scans as
        well as grants, including after an offline interval.
        """
        with self._lock:
            now = time.monotonic_ns()
            if self._pending is not None and now >= self._pending[1]:
                self._pending = None
            if self._current is not None:
                ticket, current_uid, deadline = self._current
                if now >= deadline:
                    self._current = None
                elif current_uid == uid:
                    return ticket
            return None
