"""Verify rendered release stages before they can enter the Argo root."""

from pathlib import Path

import pytest
import yaml

from ci.quality.common import command

STAGES = Path("deploy/monori/stages")


def stage_args(stage: str) -> list[str]:
    """Use exactly the values and destination declared in each application."""
    source = (
        Path("deploy/argocd/apps/monori-dev.yaml")
        if stage == "dev"
        else STAGES / "prestable-application.yaml"
    )
    app = yaml.safe_load(source.read_text())["spec"]
    name = f"monori-{stage}"
    assert app["source"]["helm"]["valueFiles"] == [f"../../{STAGES}/{stage}.yaml"]
    assert app["destination"]["namespace"] == name == app["source"]["helm"]["releaseName"]
    if stage == "prestable":
        assert "automated" not in app["syncPolicy"]
    return [
        "helm",
        "template",
        name,
        app["source"]["path"],
        "-n",
        name,
        "-f",
        str(STAGES / f"{stage}.yaml"),
    ]


@pytest.mark.parametrize("stage", ["dev", "prestable"])
def test_stage_boundaries(stage: str) -> None:
    """No production claim, fallback image, connector debug or second migrator."""
    result = command(stage_args(stage)).stdout
    manifests = list(yaml.safe_load_all(result))
    workloads = [
        doc["spec"]["template"]["spec"] for doc in manifests if doc["kind"] == "Deployment"
    ]
    assert len(workloads) == 3
    images = yaml.safe_load((STAGES / f"{stage}.yaml").read_text())["images"]
    for spec in workloads:
        assert spec["automountServiceAccountToken"] is False
        assert spec["serviceAccountName"] == f"monori-{stage}"
        for container in spec["containers"]:
            image = images[container["name"]]
            assert container["image"] == image["repository"] + "@" + image["digest"]
    assert "hostPath" not in result
    assert "MONORI_CONNECTOR_DEBUG" not in result
    assert "MONORI_BANK_LINKS" not in result
    assert (
        f"https://{stage}.monori.alchemmist.xyz/oidc/callback" in result
        if stage == "prestable"
        else "MONORI_OIDC" not in result
    )
    if stage == "dev":
        assert "ledger-dev" in result
        assert "monori_dev" in result
        assert "monori-pg-migrator" in result
        assert "Wrong Dev bootstrap target" in result
        assert "Refusing to seed a nonempty Dev schema" in result
        assert "kind: Ingress" not in result
    else:
        assert "monori-pg-migrator" not in result
        assert "MIGRATION_URL" not in result
        assert "MONORI_SSO_ONLY_USER_IDS" not in result
        assert 'name: MONORI_CONNECTIONS_READ_ONLY, value: "1"' in result
    for flag in ("MONORI_SYNC_BACKGROUND", "MONORI_SYNC_SCHEDULES", "MONORI_VERIFIED_REFRESH"):
        assert f'name: {flag}, value: "0"' in result


@pytest.mark.parametrize(
    ("stage", "override"),
    [
        ("dev", "host=monori.alchemmist.xyz"),
        ("dev", "bankLinks=true"),
        ("dev", "syncClaim="),
        ("dev", "images.sync.digest="),
        ("dev", "images.back.tag=" + "a" * 40),
        ("prestable", "oidc.enabled=false"),
        ("prestable", "oidc.onlyUserIds[0]=1"),
        ("prestable", "releaseStage=dev"),
    ],
)
def test_unsafe_stage_rejected(stage: str, override: str) -> None:
    """Reject unsafe values during rendering rather than after scheduling."""
    command([*stage_args(stage), "--set", override], allowed=(1,))
