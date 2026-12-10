"""Bound DNS source admission by fresh evidence and local wire readback."""

from collections.abc import Mapping
from dataclasses import dataclass

from tools.private_api_dns.shadow import SITES, fresh_reports, select


@dataclass(frozen=True)
class Lease:
    """An in-memory grant; reconstruct only from fresh observations after restart."""

    generation: int
    site: str
    deadline: float

    def serves(self, generation: int, answers: tuple[str, ...], monotonic: float) -> bool:
        """Admit only the verified generation before its exclusive deadline."""
        return generation == self.generation and answers == (SITES[self.site],) and monotonic < self.deadline


def admit(reports: Mapping, generation: int, observed_generation: int, answers: tuple[str, ...], *, now: float, monotonic: float) -> Lease | None:
    """Never extend source lifetime merely by replaying the same quorum evidence."""
    site = select(reports, now)
    if site is None or generation != observed_generation or answers != (SITES[site],):
        return None
    times = sorted((r['at'] for r in fresh_reports(reports, now) if r['ready'][site]), reverse=True)
    remaining = times[1] + 60 - now
    return Lease(generation, site, monotonic + remaining) if remaining > 0 else None
