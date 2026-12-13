"""Exercise only the isolated TV health check and its private route guards."""

import io
import json
import runpy
import subprocess
import sys
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ansible/scripts/grafana-tv-public.py"
VIP = "10.43.5.123"
HOST = "kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local"


def service(ip: str = VIP, port: int = 80) -> str:
    return json.dumps(
        {
            "spec": {
                "type": "ClusterIP",
                "clusterIP": ip,
                "ports": [{"name": "http-web", "protocol": "TCP", "port": port}],
            }
        }
    )


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--health-only"])
    monkeypatch.setattr(
        Path, "mkdir", Mock(side_effect=AssertionError("unexpected state creation"))
    )
    output = Mock(side_effect=[service(), VIP + "\n"])
    monkeypatch.setattr(subprocess, "check_output", output)
    http = Mock()
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", http)
    return output, http


def test_unauthenticated_health(
    probe: tuple[Mock, Mock], capsys: pytest.CaptureFixture[str]
) -> None:
    class Response(io.BytesIO):
        status = 200

    output, http = probe
    http.return_value = Response(b'{"database":"ok"}')
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert json.loads(capsys.readouterr().out) == {"healthy": True, "applied": False}
    assert output.call_args_list[0].args[0][-5:] == [
        "get",
        "svc",
        "kube-prometheus-stack-grafana",
        "-o",
        "json",
    ]
    assert output.call_args_list[1].args[0][-2:] == [HOST + ".", "A"]
    http.assert_called_once()
    req = http.call_args.args[0]
    assert req.get_method() == "GET"
    assert req.full_url == f"http://{VIP}/api/health"
    assert req.get_header("Host") == HOST
    assert not req.has_header("Authorization")


@pytest.mark.parametrize(
    ("ip", "answer", "port"),
    [
        (VIP, "", 80),
        (VIP, "10.43.1.23", 80),
        (VIP, VIP + "\n192.0.2.1", 80),
        ("192.0.2.1", "192.0.2.1", 80),
        (VIP, VIP, 443),
    ],
)
def test_bad_route_stops_before_request(
    probe: tuple[Mock, Mock], ip: str, answer: str, port: int
) -> None:
    output, http = probe
    output.side_effect = [service(ip, port), answer]
    with pytest.raises(RuntimeError, match="Grafana"):
        runpy.run_path(str(SCRIPT), run_name="__main__")
    http.assert_not_called()


@pytest.mark.parametrize("flags", [["--apply"], ["--approve-plan-hash", "fixture"]])
def test_health_never_applies(probe: tuple[Mock, Mock], flags: list[str]) -> None:
    output, http = probe
    sys.argv.extend(flags)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exc.value.code != 0
    output.assert_not_called()
    http.assert_not_called()
