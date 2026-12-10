"""Offline trust-preflight and read-only invocation checks for the regional inventory."""

import importlib.util
import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "listener_inventory",
    Path(__file__).resolve().parents[2] / "scripts/private-api-listener-inventory.py",
)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


@pytest.mark.parametrize("fault", ["wrong-alias", "absent-file", "absent-pin", None])
def test_all_pins_checked_before_running_plays(monkeypatch, tmp_path, fault):
    pins = tmp_path / "known_hosts"
    pins.touch()
    checked = []
    plays = []

    def settings(cmd, **kwargs):
        assert cmd[:2] == ["ssh", "-G"]
        host = cmd[2]
        alias = runner.HOSTS[host]
        path = pins
        if host == "socrat-2":
            if fault == "wrong-alias":
                alias = "unexpected"
            if fault == "absent-file":
                path = tmp_path / "missing"
        return f"hostname unused\nport 2222\nhostkeyalias {alias}\nuserknownhostsfile {path} /fixture/other-pins\nglobalknownhostsfile /fixture/global-revocations\n"

    def run(cmd, **kwargs):
        if cmd[0] == "ssh-keygen":
            assert cmd[1] == "-F" and cmd[3:] == ["-f", pins]
            checked.append(cmd[2])
            return SimpleNamespace(
                returncode=int(
                    fault == "absent-pin" and cmd[2] == runner.HOSTS["socrat-2"]
                )
            )
        assert cmd[0] == "ansible-playbook" and checked == list(runner.HOSTS.values())
        assert (
            "--check" in cmd
            and cmd[-1] == "../scripts/private-api-listener-inventory.yml"
        )
        host = cmd[cmd.index("--limit") + 1]
        v = json.loads(Path(cmd[cmd.index("-e") + 1][1:]).read_text())
        opts = set(shlex.split(v["ansible_ssh_args"]))
        assert {
            "StrictHostKeyChecking=yes",
            "UpdateHostKeys=no",
            "ControlPath=none",
            "ForwardAgent=no",
            "GlobalKnownHostsFile=/fixture/global-revocations",
            f"HostKeyAlias={runner.HOSTS[host]}",
            f"UserKnownHostsFile={pins} /fixture/other-pins",
        } <= opts
        plays.append(host)

    monkeypatch.setattr(runner.sp, "check_output", settings)
    monkeypatch.setattr(runner.sp, "run", run)
    if fault:
        with pytest.raises(ValueError):
            runner.main()
        assert not plays
    else:
        runner.main()
        assert plays == list(runner.HOSTS)
