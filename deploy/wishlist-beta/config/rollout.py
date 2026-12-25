"""Publish only cached, public preview readiness; HTTP requests never query Kubernetes."""

import json
import re
import ssl
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.request import Request, urlopen

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TLS = ssl.create_default_context(cafile=str(SA / "ca.crt"))
MAX_AGE = 35


class Cache:
    """Publish the timestamp and records together as one snapshot."""

    snapshot: tuple[float, dict[str, dict[str, object]]] = (0.0, {})


def read(path: str) -> dict[str, Any]:
    """Fetch one Kubernetes API object."""
    req = Request(
        "https://kubernetes.default.svc/apis/" + path,
        headers={"Authorization": "Bearer " + (SA / "token").read_text()},
    )
    with urlopen(req, context=TLS, timeout=5) as response:
        result: dict[str, Any] = json.load(response)
        return result


def refresh() -> None:
    """Periodically replace the last successful snapshot."""
    while True:
        try:
            app = read("argoproj.io/v1alpha1/namespaces/argocd/applications/wishlist-beta")[
                "status"
            ]
            resources = read("platform.kosm.io/v1alpha1/namespaces/wishlist-beta/kosmservices")
            values = {}
            for item in resources["items"]:
                meta, status = item["metadata"], item.get("status", {})
                values[meta["name"]] = {
                    "sha": meta.get("annotations", {}).get("wishlist.alchemmist.xyz/head-sha"),
                    "argoSync": app["sync"]["status"],
                    "argoHealth": app["health"]["status"],
                    "ready": status.get("phase") == "Ready"
                    and status.get("postgresReady") is True
                    and status.get("observedGeneration") == meta["generation"]
                    and status.get("current", {}).get("image") == item["spec"]["image"],
                }
            Cache.snapshot = time.monotonic(), values
        except (OSError, ValueError, KeyError) as error:
            print("Refresh failed:", type(error).__name__, flush=True)
        time.sleep(12)


class Handler(BaseHTTPRequestHandler):
    """Serve preview readiness from memory."""

    def do_GET(self) -> None:
        """Return a fresh record for one preview."""
        match = re.fullmatch(r"/status/(wishlist-pr-[1-9][0-9]{0,9})", self.path)
        updated, records = Cache.snapshot
        if not match or match[1] not in records:
            self.send_error(404)
        elif time.monotonic() - updated > MAX_AGE:
            self.send_error(503)
        else:
            body = json.dumps(records[match[1]]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


if __name__ == "__main__":
    Thread(target=refresh, daemon=True).start()
    HTTPServer(("", 8080), Handler).serve_forever()
