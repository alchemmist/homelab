"""Exercise optional host export evidence without a live collector."""

import io
import runpy
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

CHECK = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/check-otel-queue-window.py")
)
DNS = CHECK["NATIVE_ENDPOINTS"]["dns"]
IP = CHECK["NATIVE_ENDPOINTS"]["legacy"]


def scrape(logs: str | None, metrics: str | None, expected: str | None) -> dict[str, int]:
    """Simulate one scrape with separate destination labels per signal."""
    body = (
        'otelcol_exporter_queue_size{exporter="otlp/logs"} 10\n'
        'otelcol_exporter_queue_capacity{exporter="otlp/logs"} 100\n'
    )
    for key, exporter, address in [
        ("sent_log_records", "otlp/logs", logs),
        ("sent_metric_points", "otlp", metrics),
    ]:
        if address:
            body += (
                f'otelcol_exporter_{key}{{exporter="{exporter}",'
                f'server_address="{address}",server_port="4317"}} 1e3\n'
            )
    opener = Mock()
    opener.open.return_value = io.BytesIO(body.encode())
    return cast("dict[str, int]", CHECK["sample"](opener, "fixture", "otlp/logs", expected))


@pytest.mark.parametrize("address", [DNS, IP])
def test_expected_route(address: str) -> None:
    assert scrape(address, address, address)["sent_metric_points"] == 1000
    assert "sent_metric_points" not in scrape(address, None, None)


@pytest.mark.parametrize(("logs", "metrics"), [(IP, DNS), (DNS, IP), (DNS, None), (None, DNS)])
def test_partial_route_rejected(logs: str | None, metrics: str | None) -> None:
    with pytest.raises(ValueError):
        scrape(logs, metrics, DNS)


@pytest.mark.parametrize("signal", ["sent_metric_points", "sent_log_records"])
def test_progress(signal: str) -> None:
    rows = [dict.fromkeys(("sent_metric_points", "sent_log_records"), n) for n in (1, 2, 3)]
    assert CHECK["native_progress"](rows, DNS)["sent_metric_points_delta"] == 2
    for values in ((1, 1, 1), (1, 0, 3)):
        for row, value in zip(rows, values, strict=True):
            row[signal] = value
        with pytest.raises(ValueError):
            CHECK["native_progress"](rows, DNS)
