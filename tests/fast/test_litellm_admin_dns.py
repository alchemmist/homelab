"""Verify that neither maintenance helper needs a real credential to test DNS."""

import io
import json
import runpy
import subprocess
import sys
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

import pytest

FILES = Path(__file__).resolve().parents[2] / "ansible/files"
VIP = "10.43.4.123"
SERVICE = json.dumps(
    {"spec": {"type": "ClusterIP", "clusterIP": VIP, "ports": [{"protocol": "TCP", "port": 4000}]}}
)
HOST = "litellm.llm.svc.cluster.local"


@pytest.fixture(params=["configure_litellm_branding.py", "ensure_webui_litellm_key.py"])
def client(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Mock, Mock]:
    script = FILES / request.param
    monkeypatch.syspath_prepend(str(FILES))
    monkeypatch.setattr(sys, "argv", [str(script), "--check-route"])
    commands = Mock(side_effect=[SERVICE, VIP + "\n"])
    monkeypatch.setattr(subprocess, "check_output", commands)
    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=AssertionError("unexpected credential command"))
    )
    http = Mock()
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", http)
    return script, commands, http


def test_route_only(client: tuple[Path, Mock, Mock]) -> None:
    script, commands, http = client
    http.side_effect = urllib.error.HTTPError(
        "http://fixture.invalid", 401, "Unauthorized", Message(), io.BytesIO()
    )
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")
    assert exc.value.code == 0
    assert commands.call_args_list[0].args[0][1:6] == ["-n", "llm", "get", "svc", "litellm"]
    assert commands.call_args_list[1].args[0][-2:] == [HOST + ".", "A"]
    http.assert_called_once()
    req = http.call_args.args[0]
    assert req.full_url == f"http://{VIP}:4000/v1/models"
    assert req.get_header("Host") == HOST + ":4000"
    assert not req.has_header("Authorization")
    assert req.get_method() == "GET"


def test_reject_anonymous_success(client: tuple[Path, Mock, Mock]) -> None:
    script, _, http = client
    http.return_value = io.BytesIO(b"{}")
    with pytest.raises(RuntimeError, match="HTTP 401"):
        runpy.run_path(str(script), run_name="__main__")


def test_mismatch_before_secret_even_in_admin_mode(client: tuple[Path, Mock, Mock]) -> None:
    script, commands, http = client
    sys.argv.pop()
    commands.side_effect = [SERVICE, "10.43.4.124"]
    with pytest.raises(ValueError, match="DNS"):
        runpy.run_path(str(script), run_name="__main__")
    http.assert_not_called()
