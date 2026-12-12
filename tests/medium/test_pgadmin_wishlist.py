"""Check isolated Wishlist deployment and password helper boundaries."""

import json
import subprocess
import sys
from pathlib import Path

import yaml


def render(*flags: str) -> dict:
    """Index the PostgreSQL platform by object identity."""
    output = subprocess.check_output(
        [
            "helm",
            "template",
            "postgres-platform",
            "charts/postgres-platform",
            "-n",
            "postgres",
            "--set",
            ",".join(("enabled=true", *flags)),
        ],
        timeout=15,
        text=True,
    )
    return {
        (r["kind"], r["metadata"]["name"]): r for r in yaml.safe_load_all(output) if r
    }


def test_wishlist_stages() -> None:
    original = render()
    staged = render("wishlistReader=true")
    active = render("wishlistReader=true", "wishlistReaderLogin=true")
    key = ("Cluster", "pg-common")
    for identity, resource in original.items():
        if identity != key:
            assert staged[identity] == active[identity] == resource
    assert ("Deployment", "pgadmin-wishlist") not in staged
    assert not staged[key]["spec"]["managed"]["roles"][-1]["login"]
    assert active[key]["spec"]["managed"]["roles"][-1]["login"]
    assert active[key]["spec"]["postgresql"]["pg_hba"] == [
        "hostssl wishlist pgadmin_antropophag all scram-sha-256",
        "host all pgadmin_antropophag all reject",
    ]
    deployment = active["Deployment", "pgadmin-wishlist"]
    assert "pgadmin-browser-" not in str(deployment)
    assert "pgadmin-wishlist-oidc" in str(deployment)
    config = active["ConfigMap", "pgadmin-wishlist-config-browser-v4"]["data"]
    assert "pgadmin-wishlist-reader" in config["config_local.py"]
    assert "homelab-owner" not in config["config_local.py"]
    (server,) = json.loads(config["servers.json"])["Servers"].values()
    assert server["MaintenanceDB"] == "wishlist"
    assert server["SharedUsername"] == "pgadmin_antropophag"
    assert server["ConnectionParameters"]["sslmode"] == "verify-full"


def test_wishlist_helper(tmp_path: Path) -> None:
    active = render("wishlistReader=true", "wishlistReaderLogin=true")
    code = active["ConfigMap", "pgadmin-wishlist-config-browser-v4"]["data"][
        "password.py"
    ]
    helper = tmp_path / "helper.py"
    helper.write_text(code.replace("/browser-auth", str(tmp_path)))
    (tmp_path / "identity").write_text("reader@example.invalid")
    (tmp_path / "common").write_text("fixture")
    expected = dict(
        PGADMIN_USER="reader@example.invalid",
        DATABASE="wishlist",
        HOST="pg-common-rw.postgres.svc.cluster.local",
        PORT="5432",
        AUTH_SOURCE="oauth2",
        USERNAME="pgadmin_antropophag",
    )
    for invalid in [None, *expected]:
        env = {
            "PGADMIN_PASSEXEC_" + key: value if key != invalid else "wrong"
            for key, value in expected.items()
        }
        result = subprocess.run(
            [sys.executable, str(helper)],
            env=env,
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert result.returncode == int(invalid is not None)
        assert result.stdout == (b"fixture" if invalid is None else b"")
