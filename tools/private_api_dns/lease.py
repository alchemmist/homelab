"""Bound DNS source admission by fresh evidence and local wire readback."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from tools.private_api_dns.shadow import FRESH_SECONDS, SITES, fresh_reports, select

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Lease:
    """An in-memory grant; reconstruct only from fresh observations after restart."""

    generation: int
    site: str
    deadline: float

    def serves(self, generation: int, answers: "tuple[str, ...]", monotonic: float) -> bool:
        """Admit only the verified generation before its exclusive deadline."""
        return (
            generation == self.generation
            and answers == (SITES[self.site],)
            and monotonic < self.deadline
        )


def admit(
    reports: "Mapping[str, object]",
    generation: int,
    observed_generation: int,
    answers: "tuple[str, ...]",
    *,
    now: float,
    monotonic: float,
) -> "Lease | None":
    """Never extend source lifetime merely by replaying the same quorum evidence."""
    site = select(reports, now)
    if site is None or generation != observed_generation or answers != (SITES[site],):
        return None
    times = sorted(
        (
            cast("int", report["at"])
            for report in fresh_reports(reports, now)
            if cast("dict[str, bool]", report["ready"])[site]
        ),
        reverse=True,
    )
    remaining = times[1] + FRESH_SECONDS - now
    return Lease(generation, site, monotonic + remaining) if remaining > 0 else None
