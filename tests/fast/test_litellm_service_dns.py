"""Exercise the standalone LiteLLM transport with no real cluster or model."""

import io
import json
import runpy
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest

if TYPE_CHECKING:
    from email.message import Message

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/check-litellm.py"
VIP = "10.43.1.23"
SERVICE = json.dumps(
    {"spec": {"type": "ClusterIP", "clusterIP": VIP, "ports": [{"port": 4000, "protocol": "TCP"}]}}
)


def unauthorized() -> urllib.error.HTTPError:
    headers = cast("Message", {})
    return urllib.error.HTTPError("http://example.invalid", 401, "unauthorized", headers, None)


def test_default_only_checks_anonymous_route(monkeypatch: pytest.MonkeyPatch) -> None:
    output = Mock(side_effect=[SERVICE, VIP + "\n"])
    monkeypatch.setattr(subprocess, "check_output", output)
    opener = Mock()
    opener.open.side_effect = unauthorized()
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: opener)
    monkeypatch.setattr("sys.argv", [str(SCRIPT)])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert output.call_args_list[0].args[0][3:6] == ["get", "svc", "litellm"]
    assert output.call_args_list[1].args[0][-2:] == ["litellm.llm.svc.cluster.local.", "A"]
    opener.open.assert_called_once()
    req = opener.open.call_args.args[0]
    assert req.full_url == f"http://{VIP}:4000/v1/models"
    assert req.get_header("Host") == "litellm.llm.svc.cluster.local:4000"
    assert not req.has_header("Authorization") and req.get_method() == "GET"


@pytest.mark.parametrize(
    "reply", ["", "10.43.1.24", "192.0.2.1", VIP + "\n10.43.2.1", "alias.invalid."]
)
def test_unverified_service_cannot_reach_secret_or_model(
    reply: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = Mock(side_effect=[SERVICE, reply])
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(
        urllib.request, "build_opener", Mock(side_effect=AssertionError("unexpected transport"))
    )
    with pytest.raises(ValueError, match="DNS"):
        runpy.run_path(str(SCRIPT))["run"](inference=True)
    assert output.call_count == 2


def test_explicit_mode_still_revokes_after_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    output = Mock(
        side_effect=[SERVICE, VIP, json.dumps({"data": {"LITELLM_MASTER_KEY": "dGVzdA=="}})]
    )
    monkeypatch.setattr(subprocess, "check_output", output)
    opener = Mock()
    opener.open.side_effect = [
        unauthorized(),
        io.BytesIO(b'{"key":"fixture"}'),
        io.BytesIO(b'{"data":[]}'),
        io.BytesIO(b"{}"),
    ]
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: opener)
    with pytest.raises(RuntimeError, match="cannot list"):
        runpy.run_path(str(SCRIPT))["run"](inference=True)
    assert [c.args[0].selector for c in opener.open.call_args_list] == [
        "/v1/models",
        "/key/generate",
        "/v1/models",
        "/key/delete",
    ]
