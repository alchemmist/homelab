"""Every declarative common tenant grants the personal UI owner read-only access."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2] / "deploy/platform/mariadb-platform"


def test_owner_read_covers_exactly_the_managed_databases() -> None:
    databases = set()
    readable = set()
    for path in ROOT.rglob("*.yaml"):
        for doc in yaml.safe_load_all(path.read_text()):
            spec = (doc or {}).get("spec", {})
            if spec.get("mariaDbRef", {}).get("name") != "mariadb-common":
                continue
            if doc["kind"] == "Database":
                name = spec.get("name") or doc["metadata"]["name"]
                assert name.lower() not in {
                    "mysql",
                    "sys",
                    "information_schema",
                    "performance_schema",
                }
                databases.add(name.replace("_", "\\_").replace("%", "\\%"))
            if doc["kind"] == "Grant" and spec.get("username") == "pma_alchemmist":
                if spec["privileges"] == ["SHOW DATABASES"]:
                    continue
                assert spec["privileges"] == ["SELECT"]
                assert not spec.get("grantOption")
                assert spec["table"] == "*"
                readable.add(spec["database"])
    assert readable == databases
