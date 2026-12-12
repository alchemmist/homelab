#!/usr/bin/env python3
"""Register the isolated Wishlist client with the guarded pgAdmin workflow."""

import importlib.util
from pathlib import Path


def main() -> None:
    """Keep the shared client, operator journal and existing bindings separate."""
    spec = importlib.util.spec_from_file_location(
        "oidc", Path(__file__).with_name("provision-pgadmin-oidc.py")
    )
    if not spec or not spec.loader:
        raise RuntimeError("Missing pgAdmin provisioning module")
    oidc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oidc)
    origin = "https://pg-wishlist.socrat.alchemmist.xyz/"
    oidc.ADMISSION_GROUP = "pgadmin-wishlist-reader"
    oidc.CLIENT = "socrat-pgadmin-wishlist"
    oidc.APP.update(
        name="pgAdmin Wishlist",
        slug="pgadmin-wishlist",
        meta_launch_url=origin,
        meta_description="Wishlist read-only access.",
    )
    oidc.PROVIDER.update(
        name="homelab-pgadmin-wishlist",
        client_id=oidc.CLIENT,
        redirect_uris=[{"matching_mode": "strict", "url": origin + "oauth2/authorize"}],
    )
    oidc.main()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit(
            "Stopped; check private provisioning state before retrying."
        ) from None
