"""Exercise the standalone Ansible model client without credentials or a cluster."""

import argparse
import getpass
import io
import json
import runpy
import subprocess
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

CLIENT = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "ansible/files/configure_webui_model.py")
)
VIP = "10.43.2.31"


def service(ip: str = VIP) -> subprocess.CompletedProcess[str]:
    spec = {
        "type": "ClusterIP",
        "clusterIP": ip,
        "ports": [{"name": "http", "protocol": "TCP", "port": 8080}],
    }
    return subprocess.CompletedProcess([], 0, json.dumps({"spec": spec}))


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock, Mock, argparse.Namespace]:
    api = Mock(return_value=service())
    dns = Mock(return_value=VIP)
    http = Mock(return_value=io.BytesIO(b'{"features":{"auth":true}}'))
    monkeypatch.setattr(subprocess, "run", api)
    monkeypatch.setattr(subprocess, "check_output", dns)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", http)
    monkeypatch.setattr(getpass, "getpass", Mock(side_effect=AssertionError("unexpected prompt")))
    args = argparse.Namespace(
        namespace="llm", model="fixture", admin_email=None, max_output_tokens=1
    )
    return api, dns, http, args


Route = tuple[Mock, Mock, Mock, argparse.Namespace]


def test_auth_enabled_without_admin_reads_only_config(route: Route) -> None:
    _, dns, http, args = route
    result = CLIENT["configure"](args)
    assert result["skipped"]
    assert not result["changed"]
    assert dns.call_args.args[0][-2:] == ["open-webui.llm.svc.cluster.local.", "A"]
    http.assert_called_once()
    req = http.call_args.args[0]
    assert req.full_url == f"http://{VIP}:8080/api/config"
    assert req.get_header("Host") == "open-webui.llm.svc.cluster.local:8080"
    assert not req.has_header("Authorization")


def test_missing_service_still_skips(route: Route) -> None:
    api, dns, http, args = route
    api.return_value = subprocess.CompletedProcess([], 0, "")
    assert CLIENT["configure"](args)["skipped"]
    dns.assert_not_called()
    http.assert_not_called()


@pytest.mark.parametrize(
    "bad", ["", "10.43.2.32", VIP + "\n10.43.2.32", "192.0.2.1", "alias.invalid."]
)
def test_no_fallback(route: Route, bad: str) -> None:
    _, dns, http, args = route
    dns.return_value = bad
    with pytest.raises(CLIENT["ConfigurationError"], match="DNS"):
        CLIENT["configure"](args)
    http.assert_not_called()


def test_changed_answer_after_prompt_blocks_signin(
    route: Route, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, dns, http, args = route
    args.admin_email = "admin@example.invalid"
    monkeypatch.setattr(getpass, "getpass", Mock(return_value="fixture"))
    other = "10.43.2.32"
    api.side_effect = [service(), service(other)]
    dns.side_effect = [VIP, other]
    with pytest.raises(CLIENT["ConfigurationError"], match="changed"):
        CLIENT["configure"](args)
    http.assert_called_once()


def test_no_redirect() -> None:
    assert CLIENT["NoRedirect"]().redirect_request() is None


def test_cli_redacts_unexpected_errors(
    route: Route, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never return a transport exception or traceback to Ansible."""
    _, _, http, _ = route
    http.side_effect = RuntimeError("sensitive fixture")
    monkeypatch.setattr("sys.argv", ["configure", "--model", "fixture"])
    assert CLIENT["main"]() == 1
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "Unable to configure Open WebUI model defaults\n"
