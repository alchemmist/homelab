"""Exercise exact raw sample matching and coverage for the probe audit."""

import json
from copy import deepcopy

import pytest

from scripts.probe_window import DNS, HTTP, SUCCESS, TRANSFER, Payload, Series, summarize

TARGETS = [
    {"id": "status", "url": "http://example.test", "module": "http_2xx"},
    {"id": "edge-home", "url": "192.0.2.1:443", "module": "tcp_connect"},
]


def _matrix() -> Payload:
    series: list[Series] = []
    for pod in ("a", "b"):
        for target in TARGETS:
            for name, value in [(SUCCESS, "1"), (DNS, "0.1"), (HTTP, "200"), (TRANSFER, "0.1")]:
                if target["module"] == "tcp_connect" and name in (HTTP, TRANSFER):
                    continue
                labels = {
                    "job": "service-probes",
                    "pod": pod,
                    "instance": target["url"],
                    "service_id": target["id"],
                    "__name__": name,
                }
                if name == TRANSFER:
                    labels["phase"] = "transfer"
                series.append({"metric": labels, "values": [(t, value) for t in range(5, 901, 5)]})
    return {"status": "success", "data": {"resultType": "matrix", "result": series}}


def test_failed_body_and_missing_transfer_before_headers() -> None:
    data = _matrix()
    success, dns, http, transfer = data["data"]["result"][:4]
    success["values"][:2] = [(5, "0"), (10, "0")]
    dns["values"][0] = (5, "3")
    http["values"][0] = (5, "0")
    transfer["values"][:2] = [(10, "1.6")]
    result = summarize(data, 900, TARGETS)
    assert result["coverage"]
    assert result["exporters"]["a"]["status"] == {
        "observed": 180,
        "failed": 2,
        "failed_http_200": 1,
        "failed_transfer_over_1s": 1,
        "failed_slow_lookup": 1,
        "slow_lookup": 1,
    }
    assert result["exporters"]["b"]["edge"]["observed"] == 180
    assert "example.test" not in json.dumps(result)


@pytest.mark.parametrize(
    "case", ["shift", "gap", "missing", "surge", "single", "empty", "transfer"]
)
def test_incomplete(case: str) -> None:
    data = _matrix()
    rows = data["data"]["result"]
    if case == "shift":
        rows[1]["values"][0] = (5.01, "1")
    elif case == "gap":
        for row in rows:
            row["values"][2] = (11, row["values"][2][1])
    elif case == "missing":
        del rows[-2:]
    elif case == "surge":
        extra = deepcopy(rows[0])
        extra["metric"]["pod"] = "c"
        rows.append(extra)
    elif case == "single":
        del rows[6:]
    elif case == "empty":
        rows.clear()
    else:
        rows[3]["values"].pop()
    assert not summarize(data, 900, TARGETS)["coverage"]


@pytest.mark.parametrize(
    "case", ["url", "nan", "duplicate", "collision", "outside", "invalid", "wrong_phase"]
)
def test_invalid(case: str) -> None:
    data = _matrix()
    rows = data["data"]["result"]
    if case == "url":
        rows[0]["metric"]["instance"] = "wrong"
    elif case == "duplicate":
        rows.append(rows[0])
    elif case == "collision":
        rows[0]["values"].append((5, "1"))
    elif case == "wrong_phase":
        rows[3]["metric"]["phase"] = "resolve"
    else:
        rows[0]["values"][0] = {"nan": (5, "NaN"), "outside": (0, "1"), "invalid": (5, "2")}[case]
    with pytest.raises(ValueError):
        summarize(data, 900, TARGETS)
