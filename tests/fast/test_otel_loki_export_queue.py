"""Keep the deployed Loki exporter batching contract tied to the reopen fixture."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_active_batch_matches_reopen_fixture() -> None:
    """The active exporter keeps durable byte sizing while batching by records."""
    active = yaml.safe_load((ROOT / "deploy/monitoring/otel/cluster.yaml").read_text())
    overlay = yaml.safe_load(
        (ROOT / "tests/fixtures/otel-loki-queue/batching-overlay.yaml").read_text()
    )
    queue = active["exporters"]["otlp_http/loki"]["sending_queue"]
    assert queue == {
        "storage": "file_storage",
        "sizer": "bytes",
        "queue_size": 268435456,
        "num_consumers": 2,
        "block_on_overflow": True,
        **overlay["exporters"]["otlp_http/loki"]["sending_queue"],
    }
    assert active["extensions"]["file_storage"]["fsync"] is True
