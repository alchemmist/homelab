"""Install the isolated clock using existing n8n credential references only."""

import itertools
import json
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.n8n.native_api import api
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from native_api import api

NAME = "Monori mutation sweep · #851"
URL = "http://release-bridge.openhands.svc.cluster.local:8091/mutation/"


def build(control: object, *, probe: bool) -> dict[str, object]:
    """Construct the health probe or scheduled reporting workflow."""
    template = json.loads(
        (Path(__file__).resolve().parents[3] / "docs/n8n/workflow-failure-alerts.json").read_text()
    )
    nodes: list[dict[str, object]] = []

    def add(name: str, kind: str, v: float, params: dict[str, object], auth: object = None) -> None:
        node: dict[str, object] = {
            "id": str(uuid.uuid4()),
            "name": name,
            "type": "n8n-nodes-base." + kind,
            "typeVersion": v,
            "parameters": params,
            "position": [240 * len(nodes), 0],
        }
        if auth:
            node["credentials"] = {"httpHeaderAuth": auth}
            node["alwaysOutputData"] = True
        nodes.append(node)

    def post(name: str, url: str, body: str, auth: object) -> None:
        add(
            name,
            "httpRequest",
            4.2,
            dict(
                template["nodes"][-1]["parameters"],
                url=url,
                jsonBody=body,
                options={
                    "timeout": 90000,
                    "redirect": {"redirect": {"followRedirects": False}},
                },
            ),
            auth,
        )

    add(
        "Clock",
        "scheduleTrigger",
        1.2,
        {
            "rule": {
                "interval": [
                    {
                        "field": "cronExpression",
                        "expression": "0 * * * * *" if probe else "0 */5 * * * *",
                    }
                ]
            }
        },
    )
    post("Check controller", URL + ("health" if probe else "tick"), "{}", control)
    if probe:
        add(
            "Verify controller",
            "code",
            2,
            {
                "jsCode": "if($input.first().json.healthy!==true)"
                "throw Error('Controller unavailable');"
                "return $input.all();"
            },
        )
    edges = {
        left["name"]: {"main": [[{"node": right["name"], "type": "main", "index": 0}]]}
        for left, right in itertools.pairwise(nodes)
    }
    if not probe:
        auth = json.loads((Path.home() / ".config/n8n/mutation-gc-jwt.json").read_text())
        add(
            "Sandbox cleanup request",
            "webhook",
            2,
            {
                "httpMethod": "POST",
                "path": "monori-851-cleanup",
                "authentication": "jwtAuth",
                "responseMode": "lastNode",
                "responseData": "firstEntryJson",
                "options": {},
            },
        )
        nodes[-1]["credentials"] = {"jwtAuth": auth}
        nodes[-1].update(position=[0, 320], webhookId="d5f09f2e-7989-4eba-bbc8-616df477bf74")
        add(
            "Clean mutation artifacts · socrat-1",
            "code",
            2,
            {
                "jsCode": """const {active,previous}=$input.first().json.body;
if(typeof active!=='boolean') throw Error('Invalid runner state');
return [{json:{action:active?'fixtures':'sandbox',previous}}];"""
            },
        )
        nodes[-1]["position"] = [300, 320]
        edges["Sandbox cleanup request"] = {
            "main": [
                [
                    {
                        "node": "Clean mutation artifacts · socrat-1",
                        "type": "main",
                        "index": 0,
                    }
                ]
            ]
        }
    return {
        "name": NAME,
        "nodes": nodes,
        "connections": edges,
        "settings": {
            "executionOrder": "v1",
            "timezone": "Europe/Moscow",
            "errorWorkflow": "iZn7biFh6321a1w8",
            "saveDataSuccessExecution": "all",
            "saveDataErrorExecution": "all",
        },
    }


def install_cleanup() -> None:
    """Append the isolated cleanup branch without replacing live controller logic."""
    path = "workflows/9aULQcz09GNQyryp"
    current = api("GET", path)
    if (
        current["name"] != NAME
        or not current["active"]
        or current.get("activeVersionId") != current["versionId"]
    ):
        raise ValueError
    nodes = cast("list[dict[str,object]]", current["nodes"])
    edges = cast("dict[str,object]", current["connections"])
    settings = cast("dict[str,object]", current["settings"])
    generated = build(None, None, probe=False, transport="amqp")
    additions = cast("list[dict[str,object]]", generated["nodes"])[-2:]
    if [n["name"] for n in nodes[-2:]] == [n["name"] for n in additions] and nodes[-2].get(
        "webhookId"
    ) == additions[0]["webhookId"]:
        for old, new in zip(nodes[-2:], additions, strict=True):
            new["id"] = old["id"]
        nodes = nodes[:-2]
    if any(n["name"] in {a["name"] for a in additions} for n in nodes):
        raise ValueError
    key = str(additions[0]["name"])
    edges[key] = cast("dict[str,object]", generated["connections"])[key]
    result = api(
        "PUT",
        path,
        {"name": NAME, "nodes": nodes + additions, "connections": edges, "settings": settings},
    )
    print("Active:", result["active"])


def main() -> None:
    """Install the explicitly selected workflow with existing credentials."""
    if sys.argv[1:] == ["9aULQcz09GNQyryp", "--cleanup-only"]:
        install_cleanup()
        return
    workflows = cast("list[dict[str,object]]", api("GET", "workflows?limit=250")["data"])
    control = json.loads((Path.home() / ".config/n8n/release-control.json").read_text())
    body = build(control, probe="--live" not in sys.argv)
    matches = [w for w in workflows if w["name"] == NAME]
    if matches:
        [match] = matches
        if match["id"] not in sys.argv:
            msg = "Provide exact workflow ID for update"
            raise ValueError(msg)
        body["settings"] = match["settings"]
        result = api("PUT", "workflows/" + match["id"], body)
    else:
        if "--live" in sys.argv:
            msg = "Run health probe first"
            raise ValueError(msg)
        result = api("POST", "workflows", body)
    wid = cast("str", result["id"])
    print(NAME, wid)
    if not result["active"]:
        result = api("POST", "workflows/" + wid + "/activate")
    print("Active:", result["active"])


if __name__ == "__main__":
    main()
