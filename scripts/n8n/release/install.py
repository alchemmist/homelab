"""Install release admission independently of optional incident processing."""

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


class Node(TypedDict):
    """Workflow node with credential references."""

    name: str
    credentials: dict[str, object]


class Workflow(TypedDict):
    """Fields used to select an existing workflow."""

    id: str
    name: str
    active: bool
    nodes: list[Node]


def main() -> None:
    """Use native workflow API with credential references, never workflow exports on disk."""
    workflows = cast("list[Workflow]", api("GET", "workflows?limit=250")["data"])

    def credential(workflow: str, node: str, key: str) -> object:
        [source] = [w for w in workflows if w["name"] == workflow and w["active"]]
        [match] = [n for n in source["nodes"] if n["name"] == node]
        return match["credentials"][key]

    incident = "--incident-only" in sys.argv
    config = {
        "clockOnly": not incident,
        "control": json.loads((Path.home() / ".config/n8n/release-control.json").read_text()),
    }
    if incident:
        publisher = json.loads((Path.home() / ".config/n8n/monori-bot-amqp.json").read_text())
        if set(publisher) != {"id", "name"} or not publisher["id"]:
            msg = "Missing AMQP admission credential reference"
            raise ValueError(msg)
        config.update(
            chat=891074228,
            bot=publisher,
            station=credential(
                "Calendar -> Yandex Station Voice Reminder",
                "Announce via Yandex Station",
                "yandexStationApi",
            ),
        )
    for i in [1] if incident else [0]:
        body = json.loads(
            subprocess.check_output(
                ["node", str(Path(__file__).with_name("workflows.cjs"))],
                input=json.dumps(config).encode(),
            )
        )[i]
        matches = [w for w in workflows if w["name"] == body["name"]]
        if matches:
            [row] = matches
            if row["id"] not in sys.argv[1:]:
                msg = "Specify exact workflow ID for update"
                raise RuntimeError(msg)
            current = api("GET", "workflows/" + row["id"])
            body["settings"] = current["settings"]
            result = api("PUT", "workflows/" + row["id"], body)
        else:
            result = api("POST", "workflows", body)
        wid = result["id"]
        if not isinstance(wid, str):
            raise TypeError(type(wid))
        print(body["name"], wid, flush=True)
        if not result.get("active"):
            result = api("POST", "workflows/" + wid + "/activate")
        if not result["active"]:
            msg = "Activation not confirmed"
            raise RuntimeError(msg)


if __name__ == "__main__":
    main()
