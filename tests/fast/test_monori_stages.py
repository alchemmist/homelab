"""Verify both registered release stages and their commissioning boundaries."""

import json
import shutil
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest
import yaml

from ci.quality.common import command

STAGES = Path("deploy/monori/stages")


def stage_args(stage: str) -> list[str]:
    """Use exactly the values and destination declared in each application."""
    source = Path(f"deploy/argocd/apps/monori-{stage}.yaml")
    app = yaml.safe_load(source.read_text())["spec"]
    name = f"monori-{stage}"
    assert app["source"]["helm"]["valueFiles"] == [f"../../{STAGES}/{stage}.yaml"]
    assert (
        app["destination"]["namespace"] == name == app["source"]["helm"]["releaseName"]
    )
    assert app["source"]["targetRevision"] == "main"
    assert app["source"]["helm"]["parameters"] == []
    assert app["syncPolicy"]["syncOptions"] == ["CreateNamespace=false"]
    assert app["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}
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


class EnvironmentEntry(TypedDict):
    """Rendered Kubernetes environment variable with a literal value or source."""

    name: str
    value: NotRequired[str]
    valueFrom: NotRequired[dict[str, dict[str, str | bool]]]


def backend_environment(rendered: str) -> dict[str, EnvironmentEntry]:
    """Read the actual API environment, not values or another deployment."""
    [backend] = [
        container
        for item in yaml.safe_load_all(rendered)
        if item and item["kind"] == "Deployment"
        for container in item["spec"]["template"]["spec"]["containers"]
        if container["name"] == "back"
    ]
    return {entry["name"]: entry for entry in backend["env"]}


def test_production_admission_drift_rejected() -> None:
    """A changed production user set must be reviewed together with Prestable."""
    command(
        [
            "helm",
            "template",
            "monori",
            "charts/monori",
            "-n",
            "monori",
            "-f",
            "deploy/monori/values.yaml",
            "--set",
            "oidc.onlyUserIds[0]=999999",
        ],
        allowed=(1,),
    )


@pytest.mark.parametrize("stage", ["dev", "prestable"])
def test_stage_boundaries(stage: str) -> None:
    """No production claim, fallback image, connector debug or second migrator."""
    result = command(stage_args(stage)).stdout
    manifests = list(yaml.safe_load_all(result))
    workloads = [
        doc["spec"]["template"]["spec"]
        for doc in manifests
        if doc["kind"] == "Deployment"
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
        [schema] = [
            doc for doc in manifests if doc["metadata"]["name"] == "monori-schema"
        ]
        assert (
            schema["spec"]["template"]["spec"]["nodeSelector"]
            == workloads[0]["nodeSelector"]
        )
        assert "ledger-dev" in result
        assert "monori_dev" in result
        assert "monori-pg-migrator" in result
        assert "Wrong Dev bootstrap target" in result
        assert "Refusing to seed a nonempty Dev schema" in result
        assert "kind: Ingress" in result
        assert (
            "kind: Ingress"
            not in command([*stage_args(stage), "--set", "internalOnly=true"]).stdout
        )
    else:
        assert "monori-pg-migrator" not in result
        assert "MIGRATION_URL" not in result
        production = command(
            [
                "helm",
                "template",
                "monori",
                "charts/monori",
                "-n",
                "monori",
                "-f",
                "deploy/monori/values.yaml",
            ]
        ).stdout
        prod = backend_environment(production)
        stage_env = backend_environment(result)
        assert stage_env["MONORI_SSO_ONLY_USER_IDS"]["value"]
        assert stage_env["MONORI_SSO_ONLY_USER_IDS"] == prod["MONORI_SSO_ONLY_USER_IDS"]
        assert stage_env["MONORI_OIDC_ISSUER"]["value"] == (
            "https://auth.socrat.alchemmist.xyz/application/o/monori-prestable/"
        )
        assert stage_env["MONORI_OIDC_ISSUER"] != prod["MONORI_OIDC_ISSUER"]
        for key in (
            "MONORI_OIDC_CLIENT_ID",
            "MONORI_OIDC_REDIRECT_URI",
            "MONORI_OIDC_CLIENT_SECRET",
        ):
            assert stage_env[key] != prod[key]
        secret = stage_env["MONORI_OIDC_CLIENT_SECRET"]["valueFrom"]["secretKeyRef"]
        assert secret["name"] == "monori-prestable-oidc" and secret["optional"] is False
        assert 'name: MONORI_CONNECTIONS_READ_ONLY, value: "1"' in result
    for flag in (
        "MONORI_SYNC_BACKGROUND",
        "MONORI_SYNC_SCHEDULES",
        "MONORI_VERIFIED_REFRESH",
    ):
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
        ("prestable", "oidc.issuer=https://wrong.invalid"),
        (
            "prestable",
            "oidc.issuer=https://auth.socrat.alchemmist.xyz/application/o/monori/",
        ),
        ("prestable", "oidc.secretName=monori-oidc"),
        ("prestable", "oidc.clientId=socrat-monori"),
        ("prestable", "oidc.onlyUserIds[0]=1"),
        ("prestable", "releaseStage=dev"),
    ],
)
def test_unsafe_stage_rejected(stage: str, override: str) -> None:
    """Reject unsafe values during rendering rather than after scheduling."""
    command([*stage_args(stage), "--set", override], allowed=(1,))


def test_release_schema_request(tmp_path: Path) -> None:
    """Only the production hook and sync marker can change before promotion."""
    values = Path("deploy/monori/values.yaml")
    chart = tmp_path / "monori"
    shutil.copytree("charts/monori", chart)
    args = ["helm", "template", "monori", str(chart), "-n", "monori", "-f", str(values)]
    path = chart / "files/release-schema.json"
    path.unlink(missing_ok=True)
    baseline = command(args).stdout
    request = {
        "base": yaml.safe_load(values.read_text())["images"]["back"]["tag"],
        "candidate": "a" * 40,
        "digest": "sha256:" + "b" * 64,
        "run": "123",
    }
    path.write_text(json.dumps(request))
    resources = list(yaml.safe_load_all(command(args).stdout))
    original = list(yaml.safe_load_all(baseline))
    changes = [r for r in resources if r not in original]
    assert {r["kind"] for r in changes} == {"ServiceAccount", "Job"}
    [job] = [r for r in changes if r["kind"] == "Job"]
    assert job["metadata"]["name"] == "monori-schema"
    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["activeDeadlineSeconds"] == 240
    assert list(yaml.safe_load_all(command(args).stdout)) == resources
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"
    pod = job["spec"]["template"]["spec"]
    node = yaml.safe_load(values.read_text())["statefulNodeName"]
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": node}
    [container] = pod["containers"]
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert (
        container["image"]
        == "harbor.socrat.alchemmist.xyz/monori/monori@" + request["digest"]
    )
    for stage in ("dev", "prestable"):
        stage_cmd = stage_args(stage)
        stage_cmd[3] = str(chart)
        assert request["digest"] not in command(stage_cmd).stdout
    path.write_text(json.dumps(request | {"base": "0" * 40}))
    assert command(args).stdout == baseline
    for override in (
        {"digest": "latest"},
        {"candidate": request["base"]},
        {"protocol": "unknown"},
        {"sql": "SELECT 1"},
        {"run": ""},
    ):
        path.write_text(json.dumps(request | override))
        command(args, allowed=(1,))


def test_dev_public_entry_never_targets_unguarded_port() -> None:
    """The only public backend must require the Dev cookie even for registration."""
    docs = list(
        yaml.safe_load_all(
            command([*stage_args("dev"), "--set", "internalOnly=false"]).stdout
        )
    )
    [entry] = [d for d in docs if d["kind"] == "Ingress"]
    assert entry["spec"]["tls"] == [
        {"hosts": ["dev.monori.alchemmist.xyz"], "secretName": "monori-dev-tls"}
    ]
    [web] = [
        d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "monori"
    ]
    assert web["spec"]["ports"][0]["targetPort"] == 8001
    [policy] = [d for d in docs if d["metadata"]["name"] == "dev-web"]
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 8001}]
    [config] = [d for d in docs if d["metadata"]["name"] == "monori-dev-gate"]
    gate = config["data"]["dev-gate.conf"]
    assert gate.count("include /etc/monori-gate/access.conf;") == 2
    assert gate.count('proxy_set_header Cookie "";') == 2
    assert "limit_req zone=monori_dev_signup" in gate


def test_stage_solver_accepts_only_traefik() -> None:
    """Default deny must still allow the temporary HTTP-01 solver, not the API."""
    for stage in ("dev", "prestable"):
        parked = command([*stage_args(stage), "--set", "internalOnly=true"]).stdout
        assert ("stage-http01" in parked) == (stage == "prestable")
        public = command([*stage_args(stage), "--set", "internalOnly=false"]).stdout
        [rule] = [
            d["spec"]
            for d in yaml.safe_load_all(public)
            if d["metadata"]["name"] == "stage-http01"
        ]
        assert rule["podSelector"]["matchLabels"] == {
            "acme.cert-manager.io/http01-solver": "true"
        }
        [entry] = rule["ingress"]
        assert entry["ports"] == [{"protocol": "TCP", "port": 8089}]
        [source] = entry["from"]
        assert source["podSelector"]["matchLabels"] == {
            "app.kubernetes.io/name": "traefik"
        }
        assert source["namespaceSelector"]["matchLabels"] == {
            "kubernetes.io/metadata.name": "kube-system"
        }


def test_prestable_baseline_cannot_serve_or_access_ledger() -> None:
    """Never run the baseline images or allow bank traffic from the sync service."""
    args = stage_args("prestable")
    parked = list(
        yaml.safe_load_all(command([*args, "--set", "internalOnly=true"]).stdout)
    )
    assert [d["spec"]["replicas"] for d in parked if d["kind"] == "Deployment"] == [
        0,
        0,
        0,
    ]
    assert not any(d["kind"] == "Ingress" for d in parked)
    assert [d["metadata"]["name"] for d in parked if d["kind"] == "NetworkPolicy"] == [
        "stage-http01"
    ]
    [certificate] = [d for d in parked if d["kind"] == "Certificate"]
    assert certificate["spec"]["dnsNames"] == ["prestable.monori.alchemmist.xyz"]
    assert certificate["spec"]["secretName"] == "monori-prestable-tls"
    enabled = list(
        yaml.safe_load_all(command([*args, "--set", "internalOnly=false"]).stdout)
    )
    assert [d["spec"]["replicas"] for d in enabled if d["kind"] == "Deployment"] == [
        1,
        1,
        1,
    ]
    assert [d for d in enabled if d["kind"] == "Certificate"] == [certificate]
    [ingress] = [d for d in enabled if d["kind"] == "Ingress"]
    assert "cert-manager.io/cluster-issuer" not in ingress["metadata"].get(
        "annotations", {}
    )
    policies = {
        d["metadata"]["name"]: d["spec"]
        for d in enabled
        if d["kind"] == "NetworkPolicy"
    }
    assert set(policies) == {
        "prestable-api",
        "prestable-web",
        "prestable-dns",
        "stage-http01",
    }
    api = policies["prestable-api"]
    assert api["podSelector"]["matchLabels"] == {"app": "monori-back"}
    assert api["egress"][1:] == [
        {
            "to": [{"ipBlock": {"cidr": "109.173.40.247/32"}}],
            "ports": [{"protocol": "TCP", "port": 443}],
        }
    ]
    assert api["egress"][0]["ports"] == [{"protocol": "TCP", "port": 5432}]
    assert api["egress"][0]["to"][0]["podSelector"]["matchLabels"] == {
        "cnpg.io/cluster": "pg-common",
        "cnpg.io/instanceRole": "primary",
    }


def test_shared_ledger_requires_singleton_recreate() -> None:
    """Reject overlapping writers in the chart, before Argo starts a migration."""
    production = [
        "helm",
        "template",
        "monori",
        "charts/monori",
        "-n",
        "monori",
        "-f",
        "deploy/monori/values.yaml",
    ]
    for args in (production, stage_args("prestable")):
        for override in (
            "statefulRecreate=false",
            "syncReplicaCount=2",
            "backReplicaCount=2",
        ):
            command([*args, "--set", override], allowed=(1,))
