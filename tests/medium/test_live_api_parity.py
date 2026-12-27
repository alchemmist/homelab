"""Exercise the strict Live dashboard comparison without cluster access."""

import json
from unittest.mock import patch

import pytest

from scripts import live_api_parity as api

START = api.FIRST_FIXED_MS
END = START + 10800000


def test_exact_full_window() -> None:
    codes = {("200", t): 0.0 for t in range(START, END + 1, 30000)}
    groups = {("2", t): 0.0 for _, t in codes}
    with (
        patch.object(
            api, "query", side_effect=[codes, codes, codes, codes, groups, groups]
        ) as query,
        patch("time.time", return_value=END / 1000 + 25),
    ):
        assert api.check() == {"end_ms": END, "codes": 361, "classes": 361}
    assert query.call_args_list[1].args[0] == api.METRIC + "[10801s]"
    assert query.call_args_list[2].kwargs["source"] == api.Source.PROMETHEUS
    assert query.call_args_list[3].kwargs == {
        "source": api.Source.THANOS,
        "start": START / 1000,
        "end": END / 1000,
        "step": 30,
    }
    assert api.FILTER in query.call_args_list[-1].args[0]


@pytest.mark.parametrize(("delta", "age"), [(-30000, 25), (0, 61), (0, -1), (0, 25)])
def test_no_raw_scan_before_ready(delta: int, age: int) -> None:
    latest = END + delta
    with (
        patch.object(api, "query", return_value={("200", latest): 1.0}) as query,
        patch("time.time", return_value=latest / 1000 + age),
        pytest.raises(ValueError),
    ):
        api.check()
    assert all("step" not in call.kwargs for call in query.call_args_list)


@pytest.mark.parametrize("value", [{}, {("500", END): 1.0}, {("200", END): 0.0}])
def test_missing_or_different_zero(value: api.Points) -> None:
    with pytest.raises(ValueError):
        api.compare({("500", END): 0.0}, value)


@pytest.mark.parametrize("raw", ["NaN", "+Inf", "-1", "duplicate", "partial", "ok"])
def test_strict_matrix(raw: str) -> None:
    samples = [[END / 1000, "0" if raw in {"ok", "partial", "duplicate"} else raw]]
    row = {"metric": {"code": "200"}, "values": samples}
    body = {
        "status": "success",
        "warnings": ["partial"] if raw == "partial" else [],
        "data": {"resultType": "matrix", "result": [row, row] if raw == "duplicate" else [row]},
    }
    with patch.object(api, "HTTPConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps(body).encode()
        if raw == "ok":
            assert api.query("test", "code") == {("200", END): 0.0}
        else:
            with pytest.raises(ValueError):
                api.query("test", "code")
        assert "partial_response=false" in conn.request.call_args.args[1]
        conn.close.assert_called_once()


@pytest.mark.parametrize(
    ("local", "remote", "counts"), [(1, 0, (1, 0, 1)), (0, 1, (0, 1, 1)), (1, 1, (1, 1, 0))]
)
def test_distinguish_recording_from_read_path(
    local: int, remote: int, counts: tuple[int, int, int]
) -> None:
    key = ("200", END)
    with (
        patch.object(api, "query", side_effect=[{key: local}, {key: remote}]),
        pytest.raises(ValueError) as failure,
    ):
        api.verify_codes({key: 0.0}, {"step": 30.0})
    assert json.loads(str(failure.value)) == {
        "recorded_vs_prometheus": counts[0],
        "recorded_vs_thanos": counts[1],
        "prometheus_vs_thanos": counts[2],
    }
