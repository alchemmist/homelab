"""Exercise only generated remote scripts with fakes, never the live SSO runners."""

import io
import json
import runpy
import subprocess
import urllib.request
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

MODULE = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/grafana_fixture.py"))
LOGIN = "identity-smoke-0123456789"
NAME = "Temporary SSO acceptance probe"
IP = "10.43.1.23"
SERVICE = json.dumps(
    {"spec": {"type": "ClusterIP", "clusterIP": IP, "ports": [{"port": 80, "protocol": "TCP"}]}}
)
SECRET = json.dumps({"data": {"admin-user": "dGVzdA==", "admin-password": "dGVzdA=="}})


Fake = tuple[Mock, Mock, Mock, Callable[[], None]]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Fake:
    ssh = Mock()
    output = Mock()
    opener = Mock()
    monkeypatch.setattr(subprocess, "run", ssh)
    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: opener)
    monkeypatch.setenv("K3S_CONFIG_FILE", "fixture")

    def execute() -> None:
        script = tmp_path / "fixture.py"
        script.write_bytes(ssh.call_args.kwargs["input"])
        runpy.run_path(str(script))

    return ssh, output, opener, execute


def test_anonymous_check(fake: Fake) -> None:
    _, output, opener, execute = fake
    MODULE["preflight"]()
    output.side_effect = [SERVICE, IP]

    class Health(io.BytesIO):
        status = 200

    response = Health(b'{"database":"ok"}')
    opener.open.return_value = response
    execute()
    opener.open.assert_called_once()
    req = opener.open.call_args.args[0]
    assert req.selector == "/api/health"
    assert not req.has_header("Authorization")
    assert (
        req.get_header("Host")
        == "kube-prometheus-stack-grafana.cattle-monitoring-system.svc.cluster.local"
    )


def test_invalid_target_or_dns_blocks_secret(fake: Fake) -> None:
    ssh, output, opener, execute = fake
    with pytest.raises(ValueError, match="temporary acceptance login"):
        MODULE["cleanup"]("ordinary-user")
    ssh.assert_not_called()
    MODULE["cleanup"](LOGIN)
    output.side_effect = [SERVICE, "10.43.1.24"]
    with pytest.raises(ValueError, match="DNS"):
        execute()
    opener.open.assert_not_called()


@pytest.mark.parametrize(
    ("login", "name"),
    [(LOGIN, NAME), ("theme-smoke-0123456789", "Temporary theme acceptance probe")],
)
def test_only_exact_profile_selected(fake: Fake, login: str, name: str) -> None:
    _, output, opener, execute = fake
    MODULE["cleanup"](login)
    output.side_effect = [SERVICE, IP, SECRET]
    users = [
        {"login": login + "-other", "name": name, "id": 3},
        {"login": login, "name": name, "id": 12},
    ]
    opener.open.side_effect = [io.BytesIO(json.dumps({"users": users}).encode()), io.BytesIO(b"{}")]
    execute()
    assert [(c.args[0].method, c.args[0].selector) for c in opener.open.call_args_list] == [
        ("GET", "/api/users/search?query=" + login),
        ("DELETE", "/api/admin/users/12"),
    ]


@pytest.mark.parametrize(("name", "count"), [(NAME, 2), ("Temporary theme acceptance probe", 1)])
def test_ambiguous_or_different_identity_stops_after_search(
    fake: Fake, name: str, count: int
) -> None:
    _, output, opener, execute = fake
    MODULE["cleanup"](LOGIN)
    output.side_effect = [SERVICE, IP, SECRET]
    users = [{"login": LOGIN, "name": name, "id": 12}] * count
    opener.open.return_value = io.BytesIO(json.dumps({"users": users}).encode())
    with pytest.raises(RuntimeError, match="Unconfirmed"):
        execute()
    opener.open.assert_called_once()
