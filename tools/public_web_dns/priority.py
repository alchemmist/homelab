"""Compute per-owner priority decisions from a single fresh observation window."""

from collections.abc import Mapping, Sequence

PRIORITY = ("home", "moscow", "nl")


def decisions(
    owners: Sequence[str],
    rounds: Mapping[str, Mapping[str, Mapping[str, bool]]],
) -> dict[str, str | None]:
    """Require two affirmative witnesses per owner/site; None means retain and alert."""
    return {
        owner: next(
            (
                site
                for site in PRIORITY
                if sum(
                    report.get(owner, {}).get(site) is True
                    for report in rounds.values()
                )
                >= 2
            ),
            None,
        )
        for owner in owners
    }
