#!/usr/bin/env python3
"""phpMyAdmin OIDC registration; same guarded protocol as pgAdmin."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "oidc", Path(__file__).with_name("provision-pgadmin-oidc.py")
)
oidc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oidc)
oidc.HOST = "mariadb.socrat.alchemmist.xyz"
oidc.CLIENT = "socrat-phpmyadmin"
oidc.APP.update(
    name="phpMyAdmin",
    slug="phpmyadmin",
    meta_launch_url="https://" + oidc.HOST + "/",
    meta_description="Owner-only shared MariaDB browser.",
)
oidc.PROVIDER.update(
    name="homelab-phpmyadmin",
    client_id=oidc.CLIENT,
    redirect_uris=[{"matching_mode": "strict", "url": "https://" + oidc.HOST + "/oauth2/callback"}],
)

if __name__ == "__main__":
    oidc.main(namespace="mariadb")
