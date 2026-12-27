"""Offline trust-preflight and read-only invocation checks for the regional inventory."""

import importlib.util
import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "listener_inventory",
    Path(__file__).resolve().parents[2] / "scripts/private-api-listener-inventory.py",
)
assert _SPEC is not None
assert _SPEC.loader is not None
runner = importlib.util.module_from_spec(_SPEC)
cast("importlib.machinery.SourceFileLoader", _SPEC.loader).exec_module(runner)


@pytest.mark.parametrize("fault", ["wrong-alias", "absent-file", "absent-pin", None])
def test_all_pins_checked_before_running_plays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, fault: str | None
) -> None:
    """Every pin verifies before any playbook runs, read-only, with reviewed SSH options."""
    pins = tmp_path / "known_hosts"
    pins.touch()
    checked: list[str] = []
    plays: list[str] = []

    def settings(cmd: "list[str]", **_kwargs: object) -> str:
        assert cmd[:2] == ["ssh", "-G"]
        host = cmd[2]
        alias = runner.HOSTS[host]
        path = pins
        if host == "socrat-2":
            if fault == "wrong-alias":
                alias = "unexpected"
            if fault == "absent-file":
                path = tmp_path / "missing"
        return (
            "hostname unused\n"
            "port 2222\n"
            f"hostkeyalias {alias}\n"
            f"userknownhostsfile {path} /fixture/other-pins\n"
            "globalknownhostsfile /fixture/global-revocations\n"
        )

    def run(cmd: "list[str]", **_kwargs: object) -> "SimpleNamespace | None":
        if cmd[0] == "ssh-keygen":
            assert cmd[1] == "-F"
            assert cmd[3:] == ["-f", pins]
            checked.append(cmd[2])
            return SimpleNamespace(
                returncode=int(fault == "absent-pin" and cmd[2] == runner.HOSTS["socrat-2"])
            )
        assert cmd[0] == "ansible-playbook"
        assert checked == list(runner.HOSTS.values())
        assert "--check" in cmd
        assert cmd[-1] == "../scripts/private-api-listener-inventory.yml"
        host = cmd[cmd.index("--limit") + 1]
        variables = json.loads(Path(cmd[cmd.index("-e") + 1][1:]).read_text())
        opts = set(shlex.split(variables["ansible_ssh_args"]))
        expected = {
            "StrictHostKeyChecking=yes",
            "UpdateHostKeys=no",
            "ControlPath=none",
            "ForwardAgent=no",
            "GlobalKnownHostsFile=/fixture/global-revocations",
            f"HostKeyAlias={runner.HOSTS[host]}",
            f"UserKnownHostsFile={pins} /fixture/other-pins",
        }
        assert expected <= opts
        plays.append(host)
        return None

    monkeypatch.setattr(runner.sp, "check_output", settings)
    monkeypatch.setattr(runner.sp, "run", run)
    if fault:
        with pytest.raises(ValueError, match=r"unexpected SSH identity|no existing operator pin"):
            runner.main()
        assert not plays
    else:
        runner.main()
        assert plays == list(runner.HOSTS)
