"""Update the existing release clock."""

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.n8n.native_api import api
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from native_api import api

CLOCK_ID = "7ABuDt86hgzrEh7d"


def reference(name: str) -> dict[str, str]:
    """Load only an n8n credential reference, never its secret."""
    ref = cast(
        "dict[str, str]",
        json.loads((Path.home() / f".config/n8n/{name}.json").read_text()),
    )
    if set(ref) != {"id", "name"} or not all(ref.values()):
        msg = "Expected credential reference only"
        raise ValueError(msg)
    return ref


def main() -> None:
    """Update the existing, drained clock without activating it."""
    if sys.argv[1:] != [CLOCK_ID]:
        msg = "Specify the existing clock ID"
        raise SystemExit(msg)
    config = {
        "github": reference("monori-release-github"),
        "table": (Path.home() / ".config/n8n/monori-clock-table-id").read_text().strip(),
    }
    body = json.loads(
        subprocess.check_output(
            ["node", str(Path(__file__).with_name("clock.cjs"))],
            input=json.dumps(config).encode(),
        )
    )
    path = "workflows/" + CLOCK_ID
    current = api("GET", path)
    if current["id"] != CLOCK_ID or str(current["name"]).lower() != body["name"].lower():
        msg = "Unexpected workflow identity"
        raise RuntimeError(msg)
    if current["active"]:
        msg = "Deactivate and drain the clock first"
        raise RuntimeError(msg)
    settings = cast("dict[str, object]", current["settings"])
    body["settings"] = {**settings, **body["settings"]}
    result = api("PUT", path, body)
    print(body["name"], result["id"], "active=", result["active"], flush=True)


if __name__ == "__main__":
    main()
