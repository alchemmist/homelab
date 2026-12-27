"""Install the incident subworkflow first and bind the clock to its actual ID."""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_api import api


def main():
    """Use native workflow API with credential references, never workflow exports on disk."""
    workflows = api("GET", "workflows?limit=250")["data"]

    def credential(workflow, node, key):
        [source] = [w for w in workflows if w["name"] == workflow and w["active"]]
        [match] = [n for n in source["nodes"] if n["name"] == node]
        return match["credentials"][key]

    config = {
        "chat": 891074228,
        "child": "pending",
        "control": json.loads(
            (Path.home() / ".config/n8n/release-control.json").read_text()
        ),
        "bot": credential("Socrat Alerts", "Post Telegram Message", "httpHeaderAuth"),
        "station": credential(
            "Calendar -> Yandex Station Voice Reminder",
            "Announce via Yandex Station",
            "yandexStationApi",
        ),
    }
    for i in [1, 0]:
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
                raise RuntimeError("Specify exact workflow ID for update")
            result = api("PUT", "workflows/" + row["id"], body)
        else:
            result = api("POST", "workflows", body)
        wid = result["id"]
        print(body["name"], wid, flush=True)
        if not result.get("active"):
            result = api("POST", "workflows/" + wid + "/activate")
        if not result["active"]:
            raise RuntimeError("Activation not confirmed")
        config["child"] = wid


if __name__ == "__main__":
    main()
