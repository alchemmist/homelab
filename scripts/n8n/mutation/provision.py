"""Create only a new prefix-scoped writer through an operator port-forward."""

import hashlib
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "rustfs"))
if TYPE_CHECKING:
    from scripts.rustfs import n8n_objectstore as store
else:
    import n8n_objectstore as store


def main() -> None:
    """Never modify an existing policy or attach to a pre-existing user."""
    os.umask(0o077)
    root = Path.home() / ".config/homelab"
    binary = root / "rustfs-foundation/20261105T133000Z/mc"
    if (
        hashlib.sha256(binary.read_bytes()).hexdigest()
        != binary.with_suffix(".sha256sum").read_text().split()[0]
    ):
        msg = "mc checksum"
        raise ValueError(msg)
    source = root / "n8n-objectstore/storage.json"
    store.private(source)
    config = json.loads(source.read_text())
    store.validate_credentials(config)
    name = "monori-mutation-851"
    target = root / "mutation-writer.json"
    with tempfile.TemporaryDirectory() as tmp:
        alias = {
            "url": config["endpoint"],
            "accessKey": config["root"]["access"],
            "secretKey": config["root"]["secret"],
            "api": "S3v4",
            "path": "on",
        }
        Path(tmp, "config.json").write_text(
            json.dumps({"version": "10", "aliases": {"store": alias}})
        )

        def mc(*args: str, stdin: bytes | None = None) -> list[store.CommandRow]:
            return store.run(str(binary), tmp, args, stdin)

        users = {x["accessKey"] for x in mc("admin", "user", "list", "store")}
        policies = {x["policy"] for x in mc("admin", "policy", "list", "store")}
        if (
            target.exists()
            or name in users
            or name in policies
            or not any(x["key"] == "public/" for x in mc("ls", "store"))
        ):
            msg = "Check bucket or existing identity; no changes made"
            raise ValueError(msg)
        if sys.argv[1:] != ["--apply"]:
            print("Ready to create dedicated public/monori/mutation writer")
            return
        secret = secrets.token_hex(24)
        with target.open("x") as out:
            json.dump([name, secret], out)
        policy = Path(tmp, "policy.json")
        policy.write_text(
            json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": ["s3:PutObject", "s3:DeleteObject"],
                            "Resource": ["arn:aws:s3:::public/monori/mutation/*"],
                        }
                    ],
                }
            )
        )
        mc("admin", "policy", "create", "store", name, str(policy))
        mc(
            "admin",
            "user",
            "add",
            "store",
            stdin=(name + "\n" + secret + "\n").encode(),
        )
        mc("admin", "policy", "attach", "store", name, "--user", name)
        print("Writer created")


if __name__ == "__main__":
    main()
