"""Guard WAL measurement boundaries without connecting to a database."""

import io
import json
import sys
from dataclasses import asdict, replace

import pytest

from scripts.wal_interval import Sample, main, measure

FIRST = Sample(10_000_000, 123456789, 2, 1, "0000000A", 300, 500)
LAST = replace(FIRST, sample_us=12_000_000, record_bytes=310, insert_bytes=600)


def test_distinct_counters() -> None:
    assert measure(FIRST, LAST) == {
        "elapsed_us": 2_000_000,
        "record_bytes": 10,
        "insert_advance_bytes": 100,
        "record_bytes_per_second": 5,
        "insert_advance_bytes_per_second": 50,
    }
    assert measure(FIRST, replace(FIRST, sample_us=LAST.sample_us))["record_bytes"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"system_id": 9},
        {"timeline": "0000000B"},
        {"timeline": "bad"},
        {"reset_us": 4},
        {"postmaster_us": 3},
        {"sample_us": FIRST.sample_us},
        {"sample_us": FIRST.sample_us - 1},
        {"record_bytes": 299},
        {"insert_bytes": 499},
        {"reset_us": None},
        {"record_bytes": True},
    ],
)
def test_unknown_epoch_or_counter(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        measure(FIRST, Sample(**{**asdict(LAST), **change}))


@pytest.mark.parametrize("ending", ["", "\n"])
@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_private_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], count: int, ending: str
) -> None:
    lines = [json.dumps(asdict(sample)) for sample in (FIRST, LAST, LAST)]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines[:count]) + ending))
    assert main() == (0 if count == 2 else 2)
    output = capsys.readouterr()
    assert str(FIRST.system_id) not in output.out + output.err
    if count == 2:
        assert json.loads(output.out) == measure(FIRST, LAST)
    else:
        assert not output.out


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "   ",
        json.dumps({**asdict(LAST), "record_bytes": "310"}),
        json.dumps({**asdict(LAST), "timeline": "0000000a"}),
        json.dumps({**asdict(LAST), "timeline": "000000A"}),
    ],
)
def test_cli_rejects_malformed_records(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], invalid: str
) -> None:
    lines = [json.dumps(asdict(FIRST)), invalid]
    if not invalid.strip():
        lines.append(json.dumps(asdict(LAST)))
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    assert main() == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "Expected two comparable primary samples\n"
