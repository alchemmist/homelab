"""Verify manual production release and database placement."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_manual_production_release() -> None:
    """Keep the internal API manual and prevent a dedicated production database."""
    assert not (ROOT / "deploy/argocd/apps/boardgames-db.yaml").exists()
    assert not (ROOT / "charts/boardgames-db").exists()
    catalog = yaml.safe_load(
        (ROOT / "deploy/platform/postgres-platform/database-access.yaml").read_text()
    )
    assert [
        tier for tier, names in catalog["pgadminDatabases"].items() if "boardgames" in names
    ] == ["pg-common"]
    name = "boardgames-api"
    app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())["spec"]
    assert app["syncPolicy"] == {"syncOptions": ["FailOnSharedResource=true"]}
    assert app["destination"]["namespace"] == "boardgames"
    assert app["source"]["path"] == f"charts/{name}"
    values = ROOT / f"deploy/{name}/values.yaml"
    assert app["source"]["helm"]["valueFiles"] == [f"../../deploy/{name}/values.yaml"]
    assert yaml.safe_load(values.read_text())["enabled"] is True
