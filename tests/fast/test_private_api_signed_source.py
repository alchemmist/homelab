"""Signed stage readback admission brackets the wire view exactly."""

from typing import TYPE_CHECKING, cast

import pytest

from tools.private_api_dns.signed_source_trial import admit_stage

if TYPE_CHECKING:
    from tools.private_api_dns.witness_round import WitnessRound

STAGE_PORT = 25358


class Round:
    """Minimal staged round matching the admit_stage witness contract."""

    generation = 83

    def discard(self) -> None:
        """Consume the round nonce once, fail-closed."""
        self.closed = True

    def finish(self, generation: int, answers: "tuple[str, ...]") -> "tuple[int, tuple[str, ...]]":
        """Return the reviewed generation/answers pair as the grant."""
        return generation, answers


def test_stage_readback_bracketed() -> None:
    """The staged readback brackets the wire query sequence exactly."""
    seen: list[tuple[int, str]] = []

    def query(port: int, kind: str) -> "tuple[str, ...]":
        seen.append((port, kind))
        return ('"83"',) if kind == "TXT" else ("10.250.0.1",)

    result = admit_stage(cast("WitnessRound", Round()), STAGE_PORT, query)
    assert cast("tuple[int, tuple[str, ...]]", result) == (83, ("10.250.0.1",))
    assert [kind for _, kind in seen] == ["TXT", "A", "TXT"]
    answers = iter([('"83"',), ("10.250.0.1",), ('"84"',)])
    with pytest.raises(ValueError, match="CHANGED"):
        admit_stage(cast("WitnessRound", Round()), STAGE_PORT, lambda *_args: next(answers))


def test_failed_wire_read_consumes_nonce() -> None:
    """A failed wire read discards the round first so the nonce cannot be reused."""
    trial = Round()

    def timeout(*_args: object) -> "tuple[str, ...]":
        raise TimeoutError

    with pytest.raises(TimeoutError):
        admit_stage(cast("WitnessRound", trial), STAGE_PORT, timeout)
    assert trial.closed
