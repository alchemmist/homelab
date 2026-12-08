"""Deployment contracts for Tavrik's synchronous SMB application client."""

import subprocess

import pytest

from tests.medium.test_tavrik_chart import object_named, render


def test_client_is_opt_in_and_only_backend_receives_credentials() -> None:
    """The web backend alone can authenticate while legacy volumes are retained."""
    disabled = object_named(render("smb.clientEnabled=false"), "Deployment", "tavrik")
    enabled = object_named(render("smb.clientEnabled=true"), "Deployment", "tavrik")
    old = disabled["spec"]["template"]["spec"]
    pod = enabled["spec"]["template"]["spec"]
    backend = next(c for c in pod["containers"] if c["name"] == "backend")
    env = {entry["name"]: entry.get("value") for entry in backend["env"]}
    assert env["PHOTO_STORAGE_BACKEND"] == "smb"
    assert env["PHOTO_SMB_SERVER"] == "tavrik-smb.tavrik.svc.cluster.local"
    assert env["PHOTO_SMB_PORT"] == "445"
    assert env["PHOTO_SMB_SHARE"] == "photos"
    assert env["PHOTO_SMB_USERNAME"] == "tavrik"
    assert env["PHOTO_SMB_DOMAIN"] == "WORKGROUP"
    assert env["PHOTO_SMB_PASSWORD_FILE"] == "/etc/tavrik-smb/password"
    assert env["PHOTO_SMB_TEMP_ROOT"] == "/tmp/tavrik-smb"
    assert env["PHOTO_SMB_TIMEOUT_SECONDS"] == "20"
    assert env["PHOTO_STORAGE_ROOT"] == "/app/storage/photos"
    mount = next(
        m for m in backend["volumeMounts"] if m["mountPath"] == "/etc/tavrik-smb"
    )
    assert mount["readOnly"] is True
    volume = next(v for v in pod["volumes"] if v["name"] == mount["name"])
    assert volume["secret"] == {
        "secretName": "tavrik-smb",
        "defaultMode": 0o440,
        "items": [{"key": "password", "path": "password"}],
    }
    assert pod["securityContext"]["fsGroup"] == 10001
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        if container["name"] != "backend":
            assert all(
                m["name"] != mount["name"] for m in container.get("volumeMounts", [])
            )
            assert not any(
                e["name"].startswith("PHOTO_SMB_") for e in container.get("env", [])
            )
    assert [v for v in pod["volumes"] if "persistentVolumeClaim" in v] == [
        v for v in old["volumes"] if "persistentVolumeClaim" in v
    ]
    assert not any(
        v.get("secret", {}).get("secretName") == "tavrik-smb" for v in old["volumes"]
    )
    migration = object_named(render("smb.clientEnabled=true"), "Job", "tavrik-migrate")
    assert all(
        v.get("secret", {}).get("secretName") != "tavrik-smb"
        for v in migration["spec"]["template"]["spec"]["volumes"]
    )


def test_readiness_waits_for_client_but_liveness_stays_process_only() -> None:
    """An SMB outage must not cause process restart loops."""
    pods = [
        object_named(render(f"smb.clientEnabled={flag}"), "Deployment", "tavrik")[
            "spec"
        ]["template"]["spec"]
        for flag in ["false", "true"]
    ]
    for name in ["backend", "frontend"]:
        old, new = [
            next(c for c in pod["containers"] if c["name"] == name) for pod in pods
        ]
        assert new["readinessProbe"]["timeoutSeconds"] == 25
        assert new["livenessProbe"] == old["livenessProbe"]
        assert new["startupProbe"] == old["startupProbe"]
        assert new["securityContext"] == old["securityContext"]


def test_client_cannot_be_enabled_without_its_internal_server() -> None:
    """Invalid release configuration fails before reconciliation."""
    with pytest.raises(subprocess.CalledProcessError):
        render("smb.enabled=false", "smb.clientEnabled=true")


@pytest.mark.parametrize("default_chart", [False, True])
def test_disabled_client_has_no_smb_environment_or_credential(
    *, default_chart: bool
) -> None:
    """Neither chart defaults nor explicit opt-out can switch existing uploads."""
    objects = (
        render(release=False) if default_chart else render("smb.clientEnabled=false")
    )
    pod = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    for container in pod["containers"]:
        assert not any(
            e["name"].startswith("PHOTO_SMB_") for e in container.get("env", [])
        )
        assert not any(
            e["name"] == "PHOTO_STORAGE_BACKEND" and e.get("value") == "smb"
            for e in container.get("env", [])
        )
    assert not any(
        v.get("secret", {}).get("secretName") == "tavrik-smb" for v in pod["volumes"]
    )
