"""Check Wishlist group mapping and password helper boundaries."""

import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import yaml


def render(*flags: str) -> dict[tuple[str, str], dict[str, object]]:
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
    return {(r["kind"], r["metadata"]["name"]): r for r in yaml.safe_load_all(output) if r}


def test_wishlist_stages() -> None:
    original = render()
    staged = render("wishlistReader=true")
    active = render("wishlistReader=true", "wishlistReaderLogin=true")
    key = ("Cluster", "pg-common")
    for identity, resource in original.items():
        if identity != key:
            assert staged[identity] == resource
            if identity[0] not in {"ConfigMap", "Deployment"}:
                assert active[identity] == resource
    assert ("Deployment", "pgadmin-wishlist") not in staged
    assert not cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", cast("dict[str, object]", staged[key]["spec"])["managed"])[
            "roles"
        ],
    )[-1]["login"]
    assert cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", cast("dict[str, object]", active[key]["spec"])["managed"])[
            "roles"
        ],
    )[-1]["login"]
    assert cast(
        "list[str]",
        cast("dict[str, object]", cast("dict[str, object]", active[key]["spec"])["postgresql"])[
            "pg_hba"
        ],
    ) == [
        "hostssl wishlist pgadmin_wishlist_reader all scram-sha-256",
        "host all pgadmin_wishlist_reader all reject",
        "hostssl blog_updates_ledger blog_updates_ledger_app all scram-sha-256",
        "host all blog_updates_ledger_app all reject",
        "hostssl wiki_openapi_ledger wiki_openapi_ledger_app all scram-sha-256",
        "host all wiki_openapi_ledger_app all reject",
        "hostssl boardgames boardgames_migrator,boardgames_api all scram-sha-256",
        "host all boardgames_migrator,boardgames_api all reject",
        "hostssl monori monori_prestable all scram-sha-256",
        "host all monori_prestable all reject",
    ]
    assert [
        name for kind, name in active if kind == "Deployment" and name.startswith("pgadmin")
    ] == ["pgadmin"]
    deployment = active["Deployment", "pgadmin"]
    assert "pgadmin-reader-access" in str(deployment)
    assert "pgadmin-oidc" in str(deployment)
    config = cast("dict[str, str]", active["ConfigMap", "pgadmin-config-browser-v6"]["data"])
    compile(config["config_local.py"], "config_local.py", "exec")
    assert "'OAUTH2_SERVER_GROUP_CLAIM': 'groups'" in config["config_local.py"]
    assert "'pgadmin-reader-wishlist': ['Socrat (restricted)']" in config["config_local.py"]
    servers = json.loads(config["servers.json"])["Servers"]
    for group in ("Socrat", "Socrat (restricted)"):
        names = [row["Name"] for row in servers.values() if row["Group"] == group]
        assert names == ["pg-common", "pg-critical", "pg-internal"]
    for server_id, tier in (("5", "critical"), ("6", "internal")):
        locked = servers[server_id]
        assert locked["Host"] == f"pg-{tier}-rw.postgres.svc.cluster.local"
        assert locked["SharedUsername"] == "pgadmin_wishlist_reader"
        assert "PasswordExecCommand" not in locked
        assert "Password" not in locked
    server = servers["4"]
    assert server["MaintenanceDB"] == "wishlist"
    assert server["SharedUsername"] == "pgadmin_wishlist_reader"
    assert server["ConnectionParameters"]["sslmode"] == "verify-full"


def test_wishlist_helper(tmp_path: Path) -> None:
    active = render("wishlistReader=true", "wishlistReaderLogin=true")
    code = cast("dict[str, str]", active["ConfigMap", "pgadmin-config-browser-v6"]["data"])[
        "password.py"
    ]
    helper = tmp_path / "helper.py"
    helper.write_text(code.replace("/browser-auth", str(tmp_path)))
    (tmp_path / "wishlist-users").write_text("reader@example.invalid")
    (tmp_path / "global-users").write_text("owner@example.invalid")
    (tmp_path / "wishlist").write_text("fixture")
    (tmp_path / "common").write_text("global")
    expected = dict(
        PGADMIN_USER="reader@example.invalid",
        DATABASE="wishlist",
        HOST="pg-common-rw.postgres.svc.cluster.local",
        PORT="5432",
        AUTH_SOURCE="oauth2",
        USERNAME="pgadmin_wishlist_reader",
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

    for user, output in [("reader", b""), ("owner", b"global"), ("unknown", b"")]:
        params = dict(
            expected,
            PGADMIN_USER=user + "@example.invalid",
            USERNAME="pgadmin_browser",
            DATABASE="postgres",
        )
        result = subprocess.run(
            [sys.executable, str(helper)],
            env={"PGADMIN_PASSEXEC_" + k: v for k, v in params.items()},
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert result.stdout == output
        assert result.returncode == int(not output)
