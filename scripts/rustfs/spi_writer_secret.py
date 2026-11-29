#!/usr/bin/env python3
"""OFFLINE ONLY: render the dedicated SPI writer Secret; no API calls."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Final, Never, TypedDict, cast

REFUSAL_MSG = "SPI_WRITER_SECRET_PREPARATION_REFUSED"
PRIVATE_DIR_NAME = "storage.json"
JOURNAL_NAME = "bootstrap-journal.json"
OUTPUT_NAME = "spi-evidence-writer.secret.json"
WRITER_ROLE = "writer"
ROLES: Final = ("root", "reader", WRITER_ROLE)
SIGNER_ROLES: Final = ("reader", WRITER_ROLE)
ACCESS_FIELD = "access"
SIGNING_FIELD = "secret"
CREDENTIAL_FIELDS: Final = (ACCESS_FIELD, SIGNING_FIELD)
MAX_PRIVATE_FILE_BYTES = 65536
MAX_CREDENTIAL_LENGTH = 2048
PRINTABLE_LOW = 33
PRINTABLE_HIGH = 126
GROUP_WRITE_BITS = 0o077
MANIFEST_NAME = "spi-evidence-writer"
MANIFEST_NAMESPACE = "automation"
API_VERSION = "v1"
MANIFEST_KIND = "Secret"
OPAQUE_TYPE = "Opaque"
CREDENTIALS_DATA_KEY = "credentials" + ".json"


class WriterCredentials(TypedDict):
    """Writer access key and secret, as rendered into the Secret payload."""

    access: str
    secret: str


class SecretDocument(TypedDict):
    """Kubernetes Secret manifest carrying the base64 writer credentials."""

    apiVersion: str
    kind: str
    metadata: dict[str, str]
    type: str
    data: dict[str, str]


def refuse() -> Never:
    """Raise the single safe refusal message shared by every rejection path."""
    raise ValueError(REFUSAL_MSG)


def private_json(path: Path) -> dict[str, object]:
    """Read a private JSON file only when it is a small, regular, mode-0600 own object."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & GROUP_WRITE_BITS
            or st.st_size > MAX_PRIVATE_FILE_BYTES
        ):
            refuse()
        raw = stream.read(MAX_PRIVATE_FILE_BYTES + 1)
    if len(raw) > MAX_PRIVATE_FILE_BYTES:
        refuse()
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        refuse()
    return cast("dict[str, object]", loaded)


def check_credential(value: object) -> str:
    """Return one credential field after checking it is printable and size-bounded."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_CREDENTIAL_LENGTH
        or any(ord(char) < PRINTABLE_LOW or ord(char) > PRINTABLE_HIGH for char in value)
    ):
        refuse()
    return value


def read_role_credentials(row: object) -> WriterCredentials:
    """Validate one role row and return its typed access/secret pair."""
    if not isinstance(row, dict):
        refuse()
    return WriterCredentials(
        access=check_credential(row.get(ACCESS_FIELD)),
        secret=check_credential(row.get(SIGNING_FIELD)),
    )


def read_credentials(raw: dict[str, object]) -> dict[str, WriterCredentials]:
    """Validate the three role rows of storage.json and return them typed."""
    storage: dict[str, WriterCredentials] = {}
    for role in ROLES:
        storage[role] = read_role_credentials(raw.get(role))
    if len({row["access"] for row in storage.values()}) != len(ROLES):
        refuse()
    if len({row["secret"] for row in storage.values()}) != len(ROLES):
        refuse()
    return storage


def render(directory: str | Path) -> None:
    """Render the writer Secret only when storage, journal and output all agree."""
    try:
        d = Path(directory)
        st = d.lstat()
        group_writable = bool(st.st_mode & GROUP_WRITE_BITS)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or group_writable:
            refuse()
        storage = read_credentials(private_json(d / PRIVATE_DIR_NAME))
        intended = {
            storage[role]["access"]: hashlib.sha256(storage[role]["secret"].encode()).hexdigest()
            for role in SIGNER_ROLES
        }
        if private_json(d / JOURNAL_NAME) != intended:
            refuse()
        payload = json.dumps(
            dict(storage[WRITER_ROLE]),
            separators=(",", ":"),
        ).encode()
        doc: SecretDocument = {
            "apiVersion": API_VERSION,
            "kind": MANIFEST_KIND,
            "metadata": {"name": MANIFEST_NAME, "namespace": MANIFEST_NAMESPACE},
            "type": OPAQUE_TYPE,
            "data": {CREDENTIALS_DATA_KEY: base64.b64encode(payload).decode()},
        }
        output = d / OUTPUT_NAME
        if output.is_symlink():
            refuse()
        if output.exists():
            if private_json(output) != doc:
                refuse()
            return
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(doc, stream)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, ValueError):
        refuse()


def main() -> None:
    """Parse arguments and render, exiting with the safe refusal on any rejection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        render(args.private_dir)
    except (OSError, ValueError):
        raise SystemExit(REFUSAL_MSG) from None


if __name__ == "__main__":
    main()
