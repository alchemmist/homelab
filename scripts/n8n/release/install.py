"""Update the existing release clock independently of the parked incident workflow."""

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

if TYPE_CHECKING:
    from scripts.n8n.native_api import api
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from native_api import api

CLOCK_ID = "7ABuDt86hgzrEh7d"
INCIDENT_ARGUMENTS = 3


class Node(TypedDict):
    """Workflow node with credential references."""

    name: str
    credentials: dict[str, object]


class Workflow(TypedDict):
    """Fields used to select an existing workflow."""

    name: str
    active: bool
    nodes: list[Node]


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


def incident_config() -> dict[str, object]:
    """Resolve parked integration references only when explicitly selected."""
    workflows = cast("list[Workflow]", api("GET", "workflows?limit=250")["data"])
    [source] = [
        w
        for w in workflows
        if w["name"] == "Calendar -> Yandex Station Voice Reminder" and w["active"]
    ]
    [station] = [n for n in source["nodes"] if n["name"] == "Announce via Yandex Station"]
    return {
        "incidentOnly": True,
        "control": reference("release-control"),
        "chat": 891074228,
        "bot": reference("monori-bot-amqp"),
        "station": station["credentials"]["yandexStationApi"],
    }


def main() -> None:
    """Replace only the selected definition; never create or activate a workflow."""
    if sys.argv[1:] == [CLOCK_ID]:
        config: dict[str, object] = {
            "clockOnly": True,
            "github": reference("monori-release-github"),
            "ledger": reference("monori-release-ledger"),
        }
    elif (
        len(sys.argv) == INCIDENT_ARGUMENTS
        and sys.argv[1] == "--incident-only"
        and sys.argv[2] != CLOCK_ID
    ):
        config = incident_config()
    else:
        msg = "Specify the exact clock ID or --incident-only <existing-id>"
        raise SystemExit(msg)
    [body] = json.loads(
        subprocess.check_output(
            ["node", str(Path(__file__).with_name("workflows.cjs"))],
            input=json.dumps(config).encode(),
        )
    )
    path = "workflows/" + sys.argv[-1]
    current = api("GET", path)
    if current["id"] != sys.argv[-1] or str(current["name"]).lower() != body["name"].lower():
        msg = "Unexpected workflow identity"
        raise RuntimeError(msg)
    settings = cast("dict[str, object]", current["settings"])
    body["settings"] = {**settings, **body["settings"]} if sys.argv[-1] == CLOCK_ID else settings
    result = api("PUT", path, body)
    print(body["name"], result["id"], "active=", result["active"], flush=True)


if __name__ == "__main__":
    main()
