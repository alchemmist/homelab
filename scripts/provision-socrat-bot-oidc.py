#!/usr/bin/env python3
"""Socrat Bot OIDC registration; same guarded protocol as pgAdmin."""

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable


class _Iam(Protocol):
    """The shared iam helper surface used by these OIDC registrations."""

    def one(self, api: object, path: str, field: str, value: str) -> "dict[str, object] | None":
        """Return the single reviewed row matching one field value."""
        ...


class _RowsClient(Protocol):
    """Authentik row collection surface backing the binding probe."""

    def rows(self, path: str) -> "list[dict[str, object]]":
        """Collect all rows for an API path."""
        ...


class _PgadminModule(Protocol):
    """Attributes and callables mutated by one wrapped OIDC registration."""

    HOST: str
    CLIENT: str
    APP: "dict[str, object]"
    PROVIDER: "dict[str, object]"
    iam: _Iam

    def check(self, ok: object, message: str) -> None:
        """Forward a checked precondition to the shared iam gate."""
        ...

    def main(
        self,
        namespace: str = ...,
        extra_bindings: "Callable[[object, object], dict[str, object]]" = ...,
    ) -> None:
        """Run the shared guarded registration using the patched values."""
        ...


spec = importlib.util.spec_from_file_location(
    "oidc", Path(__file__).with_name("provision-pgadmin-oidc.py")
)
if spec is None or spec.loader is None:
    msg = "OIDC registration module could not be loaded"
    raise RuntimeError(msg)
loaded = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loaded)
oidc = cast("_PgadminModule", loaded)
oidc.HOST = "bot.socrat.alchemmist.xyz"
oidc.CLIENT = "socrat-bot"
oidc.APP.update(
    name="Socrat Bot",
    slug="socrat-bot",
    meta_launch_url="https://" + oidc.HOST + "/",
    meta_description="Token console for bot administrators and homelab owners.",
)
oidc.PROVIDER.update(
    name="homelab-socrat-bot",
    client_id=oidc.CLIENT,
    grant_types=["authorization_code"],
    redirect_uris=[{"matching_mode": "strict", "url": "https://" + oidc.HOST + "/oauth/callback"}],
)
READERS = "socrat-bot-admin"
ATTRS = {"homelab_public_web_role": READERS}


def reader_group(api: object) -> "dict[str, object] | None":
    """Return the reviewed readers group after verifying its guarded shape."""
    group = oidc.iam.one(api, "core/groups/", "name", READERS)
    if group:
        oidc.check(
            group["attributes"] == ATTRS
            and group["is_superuser"] is False
            and all(group[k] == [] for k in ("parents", "children", "roles")),
            "Unexpected privileged or foreign readers group",
        )
    return group


def extra_bindings(api: object, app: object) -> "dict[str, object]":
    """Report the readers-group binding that guards this application."""
    group = reader_group(api)
    rows_api = cast("_RowsClient", api)
    bindings = rows_api.rows(
        "policies/bindings/?target=" + str(cast("dict[str, object]", app)["pk"])
    )
    return (
        {READERS: group["pk"]}
        if group and any(b.get("group") == group["pk"] for b in bindings)
        else {}
    )


if __name__ == "__main__":
    oidc.main(namespace="socrat-bot", extra_bindings=extra_bindings)
