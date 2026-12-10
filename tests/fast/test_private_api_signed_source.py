import pytest

from tools.private_api_dns.signed_source_trial import admit_stage


class Round:
    generation = 83

    def discard(self):
        self.closed = True

    def finish(self, generation, answers):
        return generation, answers


def test_stage_readback_bracketed():
    seen = []

    def query(port, t):
        seen.append((port, t))
        return ('"83"',) if t == "TXT" else ("10.250.0.1",)

    assert admit_stage(Round(), 25358, query) == (83, ("10.250.0.1",))
    assert [t for _, t in seen] == ["TXT", "A", "TXT"]
    answers = iter([('"83"',), ("10.250.0.1",), ('"84"',)])
    with pytest.raises(ValueError, match="CHANGED"):
        admit_stage(Round(), 25358, lambda *_: next(answers))


def test_failed_wire_read_consumes_nonce():
    trial = Round()

    def timeout(*_):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        admit_stage(trial, 25358, timeout)
    assert trial.closed
