"""Expiry, supersession and replay contracts for solver leases."""

import time

import pytest

from services.public_entry import solver_lease


def test_cold_restart_rejects_old_replies_even_with_same_uid_and_open_round() -> None:
    first = solver_lease.SolverLease(10**10)
    old = first.begin()
    assert first.complete(old, "same")
    second = solver_lease.SolverLease(10**10)
    assert second.witness("same") is None
    pending = second.begin()
    assert not second.complete(old, "same")
    assert second.witness("same") is None
    assert second.complete(pending, "new")
    assert second.witness("same") is None
    assert second.witness("new") == pending
    assert not second.complete(pending, None)


def test_abort_supersession_and_slow_results_never_extend_the_original_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tick = [100]
    monkeypatch.setattr(time, "monotonic_ns", lambda: tick[0])
    slot = solver_lease.SolverLease(10)
    t = slot.begin()
    tick[0] = 108
    assert slot.complete(t, "one")
    proof = slot.witness("one")
    p = slot.begin()
    q = slot.begin()
    assert not slot.complete(p, None)
    slot.abort(q)
    assert not slot.complete(q, "one")
    assert slot.witness("one") == proof
    tick[0] = 110
    assert slot.witness("one") is None
    slow = slot.begin()
    tick[0] = 120
    assert not slot.complete(slow, "one")
    assert slot.witness("one") is None


def test_in_flight_witness_changes_on_denial_and_on_same_uid_readmission() -> None:
    slot = solver_lease.SolverLease(10**10)
    t = slot.begin()
    assert slot.complete(t, "same")
    before = slot.witness("same")
    assert before is not None
    assert not slot.complete(slot.begin(), None)
    assert slot.witness("same") is None
    assert slot.complete(slot.begin(), "same")
    assert slot.witness("same") != before


def test_offline_expiry_is_terminal_even_when_checked_for_another_uid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Require offline expiry to stay terminal across polls, aborts and clock resets.

    No successful poll occurs during the offline interval, and
    a clock reset must not resurrect a lease already observed
    expired.
    """
    tick = [100]
    monkeypatch.setattr(time, "monotonic_ns", lambda: tick[0])
    slot = solver_lease.SolverLease(10)
    ticket = slot.begin()
    assert slot.complete(ticket, "disposable-uid")
    pending = slot.begin()
    tick[0] = 110
    assert slot.witness("other-uid") is None
    slot.abort(pending)
    tick[0] = 100
    assert slot.witness("disposable-uid") is None
    restarted = solver_lease.SolverLease(10)
    assert not restarted.complete(ticket, "disposable-uid")
    assert restarted.witness("disposable-uid") is None
    fresh = restarted.begin()
    assert restarted.complete(fresh, "disposable-uid")
    assert restarted.witness("disposable-uid") == fresh


def test_expired_pending_round_cannot_revive_after_admission_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expired pending round cannot be revived by resetting the clock."""
    tick = [100]
    monkeypatch.setattr(time, "monotonic_ns", lambda: tick[0])
    slot = solver_lease.SolverLease(10)
    ticket = slot.begin()
    tick[0] = 110
    assert slot.witness("same") is None
    tick[0] = 100
    assert not slot.complete(ticket, "same")
    assert slot.witness("same") is None
