"""Install reviewed Ansible parsing dependencies locally, never managed-host code."""

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]


WHEEL = (
    "https://files.pythonhosted.org/packages/7f/91/"
    "6480bccd0fa2c9f59adfd0f6aec75604d999dc781ac32d5343215f139293/"
    "ansible-15.0.0-py3-none-any.whl"
)
WHEEL_SHA256 = "c15fa794d926523f0794625ccc4021fe5d799eed1fd60be110e20922fc9086e1"
CURL_HTTP_ERROR = 22


def download(url: str) -> bytes:
    """Fetch only over HTTPS, including redirects."""
    return subprocess.run(
        [
            "/usr/bin/curl",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--max-time",
            "60",
            url,
        ],
        capture_output=True,
        check=True,
        timeout=65,
    ).stdout


def install_bundled(records: list[dict[str, str]], destination: Path) -> None:
    """Use only the two locked collections from the independently pinned Ansible wheel."""
    data = download(WHEEL)
    if hashlib.sha256(data).hexdigest() != WHEEL_SHA256:
        msg = "Ansible wheel checksum mismatch"
        raise ValueError(msg)
    with ZipFile(BytesIO(data)) as archive:
        prefixes = []
        for item in records:
            if item["name"] not in {"community-general", "ansible-posix"}:
                msg = "Unreviewed collection"
                raise ValueError(msg)
            namespace, name = item["name"].split("-")
            prefix = f"ansible_collections/{namespace}/{name}/"
            info = json.loads(archive.read(prefix + "MANIFEST.json"))["collection_info"]
            if (info["namespace"], info["name"], info["version"]) != (
                namespace,
                name,
                item["version"],
            ):
                msg = "Bundled collection does not match the lock"
                raise ValueError(msg)
            prefixes.append(prefix)
        for member in archive.namelist():
            if member.startswith(tuple(prefixes)) and ".." not in Path(member).parts:
                archive.extract(member, destination)


def main() -> None:
    """Install locked collections, falling back only on Galaxy HTTP errors."""
    records = json.loads((ROOT / "ci/quality/collections.lock.json").read_text())["collections"]
    for item in records:
        if item["name"] not in {"community-general", "ansible-posix"}:
            msg = "Unreviewed collection"
            raise ValueError(msg)
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", item["version"]) or not re.fullmatch(
            r"[a-f0-9]{64}", item["sha256"]
        ):
            msg = "Invalid collection version/digest"
            raise ValueError(msg)
    executable = shutil.which("ansible-galaxy")
    if executable is None:
        msg = "Locked ansible-galaxy is required"
        raise ValueError(msg)
    destination = ROOT / ".quality-tools/collections"
    with tempfile.TemporaryDirectory(prefix="qg-collections-") as directory:
        for item in records:
            filename = item["name"] + "-" + item["version"] + ".tar.gz"
            try:
                data = download(
                    "https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/"
                    "collections/artifacts/" + filename
                )
            except subprocess.CalledProcessError as exc:
                if exc.returncode != CURL_HTTP_ERROR:
                    raise
                install_bundled(records, destination)
                return
            if hashlib.sha256(data).hexdigest() != item["sha256"]:
                msg = "Collection checksum mismatch"
                raise ValueError(msg)
            archive = Path(directory) / filename
            archive.write_bytes(data)
            subprocess.run(
                [
                    executable,
                    "collection",
                    "install",
                    str(archive),
                    "--offline",
                    "--no-deps",
                    "--collections-path",
                    str(destination),
                ],
                check=True,
                timeout=60,
            )


if __name__ == "__main__":
    main()
