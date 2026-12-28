"""One-time creation of a paired bridge credential without emitting its value."""

import json
import os
import secrets
import shlex
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.n8n.native_api import JS
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from native_api import JS


def main() -> None:
    """Stop on any existing receipt or object rather than overwriting either side."""
    os.umask(0o077)
    folder = Path.home() / ".config/n8n"
    receipt = folder / "release-control.json"
    if receipt.exists():
        msg = "Existing receipt"
        raise RuntimeError(msg)
    value = secrets.token_urlsafe(48)
    name = "Monori release control"
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "monori-release-control"},
        "stringData": {"key": value},
    }
    subprocess.run(
        ["ssh", "socrat-0", "kubectl -n openhands create -f -"],
        input=json.dumps(obj).encode(),
        timeout=20,
        check=True,
    )
    req = {
        "key": (folder / "api-key").read_text().strip(),
        "method": "POST",
        "path": "credentials",
        "body": {
            "name": name,
            "type": "httpHeaderAuth",
            "data": {"name": "X-Release-Key", "value": value},
        },
    }
    response = subprocess.check_output(
        [
            "ssh",
            "socrat-0",
            "kubectl -n automation exec -i deployment/n8n -c n8n -- node -e " + shlex.quote(JS),
        ],
        input=json.dumps(req).encode(),
        timeout=30,
    )
    with receipt.open("x") as out:
        json.dump({"name": name, "id": json.loads(response)["id"]}, out)
    print("Stored credential reference only")


if __name__ == "__main__":
    main()
