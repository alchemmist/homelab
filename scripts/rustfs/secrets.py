#!/usr/bin/env python3
"""Render dedicated Secret manifests into private files; never apply or print them."""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

IDENTITY_ROLES = ("root", "reader", "writer")
EXPECTED_IDENTITIES = 3


def main() -> None:
    """Execute main.

    The writer Secret is held separately for later SPI activation
    and is never mounted now.
    """
    p = argparse.ArgumentParser()
    p.add_argument("--private-dir", type=Path, required=True)
    a = p.parse_args()
    d = a.private_dir
    spec = importlib.util.spec_from_file_location(
        "bootstrap", Path(__file__).with_name("bootstrap.py")
    )
    if spec is None or spec.loader is None:
        msg = "Cannot load RustFS bootstrap"
        raise ImportError(msg)
    b: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    st = d.lstat()
    if not d.is_dir() or d.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        msg = "private directory required"
        raise ValueError(msg)
    b.private(d / "storage.json")
    b.private(d / "rustfs-client.json")
    storage = json.loads((d / "storage.json").read_text())
    client = json.loads((d / "rustfs-client.json").read_text())
    if any(
        len({storage[x][field] for x in IDENTITY_ROLES}) != EXPECTED_IDENTITIES
        for field in ("access", "secret")
    ):
        msg = "separate identities and secrets required"
        raise ValueError(msg)
    objects = []
    for role in IDENTITY_ROLES:
        values = {
            "access-key": storage[role]["access"],
            "secret-key": storage[role]["secret"],
        }
        objects.append(("rustfs-" + role, values))
    objects.append(
        (
            "rustfs-oidc",
            {
                "client-id": client["client_id"],
                "client-secret": client["client_secret"],
            },
        )
    )
    for name, values in objects:
        doc = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": "rustfs"},
            "type": "Opaque",
            "data": {k: base64.b64encode(v.encode()).decode() for k, v in values.items()},
        }
        path = d / (name + ".secret.json")
        if path.exists():
            b.private(path)
            if json.loads(path.read_text()) != doc:
                msg = "existing Secret output mismatch; rotate explicitly"
                raise ValueError(msg)
        else:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f)
    print("Private Secret files prepared. No API calls. Writer remains unmounted.")


if __name__ == "__main__":
    try:
        main()
    except (ImportError, OSError, RuntimeError, ValueError):
        msg = "Secret preparation refused; inspect private inputs; nothing printed."
        raise SystemExit(msg) from None
