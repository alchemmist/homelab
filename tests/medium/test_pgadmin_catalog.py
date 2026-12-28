"""Verify role preparation never implies user admission or an SQL login."""

import subprocess
import tomllib
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/platform/postgres-platform/database-access.yaml"


def render(name: str, catalog: dict[str, object]) -> list[dict[str, object]]:
    """Render the production Helm inputs, substituting only the catalog."""
    if name == "authentik":
        settings = tomllib.loads((ROOT / "kosm.toml").read_text())[name]
        assert settings["enabled"] is True
        files = [
            ROOT / settings["extensions"]["pgadmin_databases"],
            ROOT / "deploy/platform/authentik/values.yaml",
        ]
        args = [
            "helm",
            "template",
            name,
            str(ROOT / "charts/authentik"),
            "-n",
            settings.get("namespace", "identity"),
        ]
        overrides = {}
    else:
        app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())["spec"]
        source = app["source"]
        path = ROOT / source["path"]
        helm = source["helm"]
        files = [(path / f).resolve() for f in helm["valueFiles"]]
        args = ["helm", "template", name, str(path), "-n", app["destination"]["namespace"]]
        overrides = helm.get("valuesObject", {})
    assert CATALOG in files
    for value in files:
        args.extend(["-f", "-" if value == CATALOG else str(value)])
    for key, value in overrides.items():
        args.extend(["--set", f"{key}={str(value).lower()}"])
    result = subprocess.run(
        args,
        input=yaml.safe_dump(catalog),
        text=True,
        capture_output=True,
        check=True,
        timeout=20,
    )
    return [obj for obj in yaml.safe_load_all(result.stdout) if obj]


def test_catalog_pairs_and_new_project() -> None:
    data = yaml.safe_load(CATALOG.read_text())
    databases = data["pgadminDatabases"]
    databases["pg-internal"].append("future_project")
    resources = render("postgres-platform", data)
    expected = set()
    for cluster, names in databases.items():
        (resource,) = [
            r
            for r in resources
            if r["kind"] == "Cluster"
            and cast("dict[str, object]", r["metadata"])["name"] == cluster
        ]
        managed = cast("dict[str, object]", resource["spec"])["managed"]
        roles = cast("list[dict[str, object]]", cast("dict[str, object]", managed)["roles"])
        assert len({r["name"] for r in roles}) == len(roles)
        for db in names:
            key = f"{cluster}-{db}" if db in {"app", "postgres"} else db
            for mode in ("reader", "writer"):
                expected.add(f"pgadmin-{mode}-{key}")
                assert {
                    "name": f"{db}_{mode}",
                    "login": False,
                    "ensure": "present",
                } in roles
    identity = render("authentik", data)
    (cm,) = [
        r
        for r in identity
        if r["kind"] == "ConfigMap"
        and cast("dict[str, object]", r["metadata"])["name"] == "authentik-pgadmin-groups"
    ]
    groups = yaml.safe_load(str(cast("dict[str, object]", cm["data"])["pgadmin-groups.yaml"]))[
        "entries"
    ]
    assert {g["identifiers"]["name"] for g in groups} == expected
    assert len(groups) == len(expected)
    for group in groups:
        assert group["model"] == "authentik_core.group"
        assert group["state"] == "created"
        assert group["attrs"] == {"is_superuser": False}
    (worker,) = [
        r
        for r in identity
        if r["kind"] == "Deployment"
        and cast("dict[str, object]", r["metadata"])["name"] == "authentik-worker"
    ]
    worker_spec = cast("dict[str, object]", worker["spec"])
    volumes = cast(
        "list[dict[str, object]]",
        cast(
            "dict[str, object]",
            cast("dict[str, object]", cast("dict[str, object]", worker_spec["template"])["spec"])[
                "volumes"
            ],
        ),
    )
    assert any(
        cast("dict[str, object]", v.get("configMap", {})).get("name")
        == cast("dict[str, object]", cm["metadata"])["name"]
        for v in volumes
    )


@pytest.mark.parametrize(
    "bad_name", ["wishlist", "pgadmin", "pg_role", "template0", "bad/name", "x" * 57]
)
def test_reject_ambiguous_or_reserved_group(bad_name: str) -> None:
    data = yaml.safe_load(CATALOG.read_text())
    data["pgadminDatabases"]["pg-internal"].append(bad_name)
    with pytest.raises(subprocess.CalledProcessError):
        render("authentik", data)
