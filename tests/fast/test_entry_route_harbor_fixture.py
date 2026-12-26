"""Verify all five Harbor paths and reject partial output."""

import subprocess

import pytest
import yaml

from ci.quality.closed_harbor_paths import owner_command, owner_settings
from ci.quality.common import command
from services.public_entry import harbor_fixture as harbor


def test_real_harbor_owner_preserves_all_five_tls_routes() -> None:
    http = harbor.render(source_strict=False)["http"]
    expected = {
        "api": "core",
        "c": "core",
        "v2": "core",
        "service": "core",
        "portal": "portal",
    }
    assert set(http["routers"]) == {"harbor-" + name for name in expected}
    for name, target in expected.items():
        path = "/" if name == "portal" else "/" + name + "/"
        rule = f"Host(`harbor.socrat.alchemmist.xyz`) && PathPrefix(`{path}`)"
        assert http["routers"]["harbor-" + name] == {
            "rule": rule,
            "priority": len(rule.encode()),
            "tls": {},
            "entryPoints": ["websecure"],
            "service": "harbor-" + target,
        }
    assert http["services"] == {
        "harbor-" + target: {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [
                    {"url": f"http://harbor-{target}.harbor.svc.cluster.local:80"}
                ],
            }
        }
        for target in ["core", "portal"]
    }
    with pytest.raises(ValueError, match="unsupported Harbor prefix mode"):
        harbor.render(source_strict=True)


def test_alternate_route_prevents_any_cli_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = owner_command()
    raw = command(argv, stdin=owner_settings()).stdout
    extra = yaml.safe_dump(
        {
            "apiVersion": "gateway.networking.k8s.io/v1",
            "kind": "HTTPRoute",
            "metadata": {"name": "other"},
        }
    )
    monkeypatch.setattr(
        harbor,
        "command",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            argv, 0, raw + "\n---\n" + extra, ""
        ),
    )
    assert harbor.main(["--source-prefix-mode", "literal"]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    assert streams.err == "Rejected Harbor route (ValueError); no routes emitted.\n"
