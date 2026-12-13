"""Exercise the WebUI operator route without a real login or terminal key."""

import getpass
import io
import json
import runpy
import subprocess
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/connect-open-terminal.py"
VIP = "10.43.1.25"


class _Response(io.BytesIO):
    """A BytesIO body that carries the HTTP status attribute the script reads."""

    status = 200


def service(ip: str = VIP) -> str:
    return json.dumps(
        {
            "spec": {
                "type": "ClusterIP",
                "clusterIP": ip,
                "ports": [{"port": 8080, "protocol": "TCP"}],
            }
        }
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    output = Mock(side_effect=[service(), VIP + "\n"])
    monkeypatch.setattr(subprocess, "check_output", output)
    opener = Mock()
    response = _Response(b'{"status":true}')
    opener.open.return_value = response
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: opener)
    monkeypatch.setattr(getpass, "getpass", Mock(side_effect=AssertionError("unexpected prompt")))
    return output, opener


def test_health_only(client: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch) -> None:
    output, opener = client
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--health-only"])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert output.call_args_list[0].args[0][3:6] == ["get", "svc", "open-webui"]
    assert output.call_args_list[1].args[0][-2:] == ["open-webui.llm.svc.cluster.local.", "A"]
    opener.open.assert_called_once()
    req = opener.open.call_args.args[0]
    assert req.full_url == f"http://{VIP}:8080/health"
    assert req.get_header("Host") == "open-webui.llm.svc.cluster.local:8080"
    assert not req.has_header("Authorization") and req.get_method() == "GET"


@pytest.mark.parametrize(
    "reply", ["", "10.43.1.24", "192.0.2.1", VIP + "\n10.43.2.1", "alias.invalid."]
)
def test_dns_mismatch_blocks_prompt(client: tuple[Mock, Mock], reply: str) -> None:
    output, opener = client
    output.side_effect = [service(), reply]
    with pytest.raises(ValueError, match="DNS"):
        runpy.run_path(str(SCRIPT))["run"]("admin@example.invalid")
    opener.open.assert_not_called()


def test_prompt_address_change_blocks_signin(
    client: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch
) -> None:
    output, opener = client
    other = "10.43.1.26"
    output.side_effect = [service(), VIP, service(other), other]
    monkeypatch.setattr(getpass, "getpass", lambda _: "fixture")
    with pytest.raises(RuntimeError, match="changed"):
        runpy.run_path(str(SCRIPT))["run"]("admin@example.invalid")
    opener.open.assert_called_once()
    assert opener.open.call_args.args[0].selector == "/health"
