"""Run the SSH payload against local fakes only; never invoke provisioning."""

import base64
import io
import json
import runpy
import subprocess
import urllib.request
from pathlib import Path
from types import CodeType
from unittest.mock import Mock

import pytest

N8N = Path(__file__).resolve().parents[2] / "scripts/n8n"
VIP = "10.43.5.123"
SERVICE = json.dumps(
    {"spec": {"type": "ClusterIP", "clusterIP": VIP, "ports": [{"protocol": "TCP", "port": 4000}]}}
)


def found(*keys: str) -> subprocess.CompletedProcess[str]:
    data = {key: base64.b64encode(b"fixture").decode() for key in keys}
    return subprocess.CompletedProcess([], 0, json.dumps({"data": data}))


MISSING = subprocess.CompletedProcess([], 1, "", "(NotFound)")


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> tuple[CodeType, Mock, Mock, Mock]:
    monkeypatch.syspath_prepend(str(N8N))
    source = runpy.run_path(str(N8N / "provision_spi_secrets.py"))["REMOTE"]
    run = Mock()
    output = Mock()
    opener = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: opener)
    return compile(source, "<spi fixture>", "exec"), run, output, opener


@pytest.mark.parametrize("bad", ["", "10.43.1.1", "alias.invalid.", VIP + "\n192.0.2.1"])
def test_dns_failure_precedes_mutations_and_master_key(
    remote: tuple[CodeType, Mock, Mock, Mock], bad: str
) -> None:
    code, run, output, opener = remote
    run.side_effect = [MISSING]
    output.side_effect = [SERVICE, bad]
    with pytest.raises(ValueError, match="LiteLLM DNS"):
        exec(code, {})
    run.assert_called_once()
    assert run.call_args.args[0][-5:] == ["get", "secret", "spi-triage", "-o", "json"]
    opener.open.assert_not_called()


def test_existing_worker_needs_no_model_route(remote: tuple[CodeType, Mock, Mock, Mock]) -> None:
    code, run, output, opener = remote
    run.side_effect = [found("WORKER_TOKEN", "BOT_INTERNAL_TOKEN"), found("token"), found("token")]
    exec(code, {})
    output.assert_not_called()
    opener.open.assert_not_called()
    assert all("get" in c.args[0] for c in run.call_args_list)


def test_new_worker_only_uses_verified_model_service(
    remote: tuple[CodeType, Mock, Mock, Mock],
) -> None:
    code, run, output, opener = remote
    output.side_effect = [SERVICE, VIP + "\n"]
    run.side_effect = [
        MISSING,
        found("token"),
        found("LITELLM_MASTER_KEY"),
        found("grafana-token"),
        None,
        found("INTERNAL_TOKEN"),
        None,
        found("token"),
    ]
    opener.open.return_value = io.BytesIO(b'{"key":"fixture"}')
    exec(code, {})
    assert output.call_args_list[0].args[0][-7:] == [
        "-n",
        "llm",
        "get",
        "svc",
        "litellm",
        "-o",
        "json",
    ]
    assert output.call_args_list[1].args[0][-2:] == ["litellm.llm.svc.cluster.local.", "A"]
    opener.open.assert_called_once()
    req = opener.open.call_args.args[0]
    assert req.full_url == f"http://{VIP}:4000/key/generate"
    assert req.get_header("Host") == "litellm.llm.svc.cluster.local:4000"
