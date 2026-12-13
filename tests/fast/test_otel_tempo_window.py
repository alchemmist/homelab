"""Sampler destination, series integrity and progress checks."""

import runpy
from pathlib import Path
from typing import cast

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


def late_row(
    zero: int = 0, short: int = 4, long: int = 4, count: int = 5, seconds: int = 1873
) -> dict[str, object]:
    values = (zero, short, long, count, count, seconds)
    lines = [
        f"{name} {value}\n".encode()
        for name, value in zip(CHECK["LATE_SERIES"].values(), values, strict=True)
    ]
    return cast("dict[str, object]", CHECK["parse"]([*scrape(IP), *lines], IP))


def test_late_history_does_not_count_as_new_traffic() -> None:
    row = late_row()
    result = CHECK["summarize"]([row, row])["late_arrivals"]
    assert result["invocation"] == {
        "observations": 5,
        "over_1000s": 1,
        "single_over_1000s_recorded_range": [1853, 1869],
    }
    assert result["window"] == {"observations": 0, "over_1000s": 0}
    assert CHECK["summarize"]([CHECK["parse"](scrape(IP), IP), row])["late_arrivals"] is None


def test_late_window_is_a_histogram_delta_not_a_cumulative_sum() -> None:
    first = late_row()
    last = late_row(count=6, seconds=3873)
    result = CHECK["summarize"]([first, last])["late_arrivals"]
    assert result["invocation"] == {"observations": 6, "over_1000s": 2}
    assert result["window"]["single_over_1000s_recorded_range"] == [2000, 2000]
    with pytest.raises(ValueError, match="decreasing"):
        CHECK["summarize"]([last, first, last])


def test_reject_partial_or_inconsistent_late_histograms() -> None:
    with pytest.raises(ValueError, match="incomplete"):
        CHECK["parse"]([*scrape(IP), f"{CHECK['LATE_SERIES']['count']} 1\n".encode()], IP)
    with pytest.raises(ValueError, match="buckets"):
        late_row(short=5, long=4)
    with pytest.raises(ValueError, match="sum"):
        late_row(seconds=1001)
    with pytest.raises(ValueError, match="sum"):
        late_row(count=4, seconds=21)
    with pytest.raises(ValueError, match="sum"):
        CHECK["summarize"]([late_row(), late_row(count=6, seconds=1874)])
