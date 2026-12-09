"""Configure private deployment project and scoped robots. Credentials stay on disk.

Harbor seeds a public library project; it is not left public as
a default.
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast

root = Path(sys.argv[1])
password = json.loads((root / "private-values.json").read_text())["harborAdminPassword"]
base = "https://harbor.socrat.alchemmist.xyz/api/v2.0"
auth = "Basic " + base64.b64encode(("admin:" + password).encode()).decode()


def api(method: str, path: str, payload: dict[str, object] | None = None) -> object:
    """Call one Harbor v2.0 API method and decode its JSON body when present."""
    req = urllib.request.Request(
        base + path,
        method=method,
        headers={"Authorization": auth, "Content-Type": "application/json"},
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    with urllib.request.urlopen(req, timeout=60) as response:
        body = response.read()
        return cast("object", json.loads(body)) if body else None


projects = cast("list[dict[str, object]]", api("GET", "/projects?name=homelab"))
if not any(p["name"] == "homelab" for p in projects):
    api(
        "POST",
        "/projects",
        {"project_name": "homelab", "metadata": {"public": "false"}, "storage_limit": 80 * 1024**3},
    )
api("PUT", "/projects/homelab", {"metadata": {"public": "false"}})
library = cast("list[dict[str, object]]", api("GET", "/projects?name=library"))
if any(p["name"] == "library" for p in library):
    api("PUT", "/projects/library", {"metadata": {"public": "false"}})

for name, actions in [("ci-push", ["pull", "push"]), ("cluster-pull", ["pull"])]:
    path = root / (name + ".json")
    if path.exists():
        continue
    existing = cast("list[dict[str, object]]", api("GET", "/robots?page_size=100"))
    if any(r["name"] == "robot$homelab+" + name for r in existing):
        msg = "Robot exists but local credential is missing; rotate explicitly"
        raise RuntimeError(msg)
    result = cast(
        "dict[str, object]",
        api(
            "POST",
            "/robots",
            {
                "name": name,
                "description": "Managed homelab " + name,
                "duration": 90,
                "level": "project",
                "disable": False,
                "permissions": [
                    {
                        "kind": "project",
                        "namespace": "homelab",
                        "access": [{"resource": "repository", "action": a} for a in actions],
                    }
                ],
            },
        ),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f)
print("Private homelab project and scoped 90-day robot credentials ready.")
