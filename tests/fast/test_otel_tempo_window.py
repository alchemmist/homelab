"""Sampler destination, series integrity and progress checks."""

import runpy
from pathlib import Path

import pytest

CHECK = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/check-otel-tempo-window.py")
)
DNS = CHECK["DNS"]
IP = "10.43.12.201"


def scrape(address: str) -> list[bytes]:
    lines = [f"{name} 0\n".encode() for name in CHECK["SERIES"].values()]
    lines.append(
        (
            f'otelcol_exporter_sent_spans{{exporter="otlp/tempo",'
            f'server_address="{address}",server_port="4317"}} 1.02e+03\n'
        ).encode()
    )
    return lines


@pytest.mark.parametrize("address", [DNS, IP])
def test_empty_queue_does_not_hide_new_input(address: str) -> None:
    first = CHECK["parse"](scrape(address), address)
    assert first["sent"] == 1020
    second = dict(first, accepted=13, new=11, sampled=2, skipped=1, sent=1021)
    result = CHECK["summarize"]([first, second])
    assert result["peak_sampled_queue_bytes"] == 0
    assert result["new_minus_decisions_range"] == [0, 8]
    assert result["accepted_per_interval"] == [13]
    assert result["export_progress"]


@pytest.mark.parametrize(
    "lines",
    [
        scrape(IP),
        scrape(DNS) + scrape(IP)[-1:],
        scrape(DNS)[:-1],
        scrape(DNS)[1:],
        scrape(DNS) + scrape(DNS)[:1],
    ],
)
def test_reject_wrong_or_incomplete_series(lines: list[bytes]) -> None:
    with pytest.raises(ValueError):
        CHECK["parse"](lines, DNS)


def test_queue_drain_is_not_a_counter_reset() -> None:
    row = CHECK["parse"](scrape(DNS), DNS)
    result = CHECK["summarize"]([dict(row, queue=55), row])
    assert not result["export_progress"]
    with pytest.raises(ValueError, match="counter reset"):
        CHECK["summarize"]([row, dict(row, sent=0), row])
