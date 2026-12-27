"""Offline controller transport contracts, without importing the dashboard publisher."""

import io
import json
import runpy
import subprocess
import sys
import urllib.error
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path
from typing import Protocol, cast
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
TRANSPORT = runpy.run_path(str(SCRIPTS / "controller_service.py"))
HOST = "kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local"
VIP = "10.43.5.123"
CMD = ["kubectl", "-n", "cattle-monitoring-system"]


def service(ip: str = VIP, port: int = 80) -> str:
    return json.dumps(
        {
            "spec": {
                "type": "ClusterIP",
                "clusterIP": ip,
                "ports": [{"protocol": "TCP", "port": port}],
            }
        }
    )


@pytest.mark.parametrize(
    ("ip", "answer", "port"),
    [
        (VIP, "", 80),
        (VIP, "10.43.5.124", 80),
        (VIP, VIP + "\n" + VIP, 80),
        ("192.0.2.1", "192.0.2.1", 80),
        (VIP, VIP, 443),
    ],
)
def test_invalid_destination_stops_before_secret(
    ip: str, answer: str, port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = runpy.run_path(str(SCRIPTS / "n8n/provision_yandex_alerts.py"))["REMOTE"]
    output = Mock(side_effect=[service(ip, port), answer])
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"method":"GET","path":"/api/health"}'))
    with pytest.raises(ValueError, match="Grafana"):
        exec(compile(remote, "<fixture>", "exec"), {})
    assert all("secret" not in call.args[0] for call in output.call_args_list)


def test_verified_route_ignores_proxy_and_refuses_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = Mock(side_effect=[service(), VIP + "\n"])
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:8888")
    seen: list[str] = []

    def respond(handler: object, req: urllib.request.Request) -> object:
        seen.append(req.host)
        assert len(seen) == 1
        headers = Message()
        headers["Location"] = "http://other.invalid/new"
        reply = urllib.response.addinfourl(io.BytesIO(), headers, req.full_url, 302)

        class _WithMsg(Protocol):
            msg: str

        cast("_WithMsg", reply).msg = "Redirect"
        return reply

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", respond)
    origin, opener = TRANSPORT["grafana_transport"](CMD)
    assert output.call_args_list[1].args[0][-2:] == [HOST + ".", "A"]
    with pytest.raises(urllib.error.HTTPError) as err:
        opener.open(urllib.request.Request(origin + "/api/health", headers={"Host": HOST}))
    assert err.value.code == 302
    assert seen == [VIP]
