"""Keep the local DB/web smoke independent of the enabled corporate VPN release."""

from pathlib import Path

import pytest

from tests.support.tavrik_runtime_smoke import Smoke


def test_runtime_smoke_uses_only_synthetic_db_web_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Render the real release without Docker or any corporate connection."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///unused-fixture.sock")
    smoke = Smoke(tmp_path / "unused-docker-config", tmp_path)

    assert set(smoke.containers) == {"backend", "frontend"}
    assert not smoke.web.get("initContainers")
    assert not any(volume["name"].startswith("vpn-") for volume in smoke.web["volumes"])
    for container in [*smoke.containers.values(), smoke.migration]:
        for entry in container.get("env", []):
            if "valueFrom" in entry:
                reference = entry["valueFrom"]["secretKeyRef"]
                assert reference["key"] in smoke.fixtures[reference["name"]]
    backend_env = {entry["name"]: entry for entry in smoke.containers["backend"]["env"]}
    assert backend_env["LDAP_ALLOW_PLAIN_VPN"]["value"] == "0"
    for container in smoke.containers.values():
        assert container["livenessProbe"]
