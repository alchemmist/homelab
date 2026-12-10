"""Verify expected Rancher-managed nodes match the cluster state."""

import http.client
import json
import socket
import ssl
import subprocess
import urllib.request
from collections.abc import Callable
from typing import Protocol, cast

_JSON = dict[str, object]
_ITEMS = list[dict[str, object]]
_HTTP_OK = 200


def kubectl(*arguments: str) -> _JSON:
    """Run kubectl with JSON output and return the decoded object."""
    return cast(
        "_JSON",
        json.loads(
            subprocess.check_output(
                ["kubectl", *arguments, "-o", "json"],
                stderr=subprocess.DEVNULL,
            )
        ),
    )


def _name(item: dict[str, object]) -> str:
    """Return the metadata name of one API object."""
    return cast("str", cast("_JSON", item["metadata"])["name"])


class _RedirectableHTTPSConnection(Protocol):
    """An HTTPS connection whose private socket factory is replaceable."""

    _create_connection: Callable[[str, float | None, tuple[str, int] | None], object] | object


def verify() -> None:
    """Verify."""
    expected = sorted(_name(node) for node in cast("_ITEMS", kubectl("get", "nodes")["items"]))
    tokens = cast("_ITEMS", kubectl("get", "tokens.management.cattle.io")["items"])
    token = next(
        item
        for item in tokens
        if not item.get("expired") and item.get("token") and item.get("enabled") is not False
    )
    authorization = "Bearer " + _name(token) + ":" + cast("str", token["token"])
    pods = cast(
        "_ITEMS", kubectl("-n", "cattle-system", "get", "pods", "-l", "app=rancher")["items"]
    )
    endpoints = [
        (
            _name(pod),
            "http://" + cast("str", cast("_JSON", pod["status"])["podIP"]),
        )
        for pod in pods
    ]
    endpoints.extend(("gateway-" + address, address) for address in ("10.250.0.1", "10.250.0.3"))
    for name, endpoint in endpoints:
        headers = {
            "Authorization": authorization,
            "Host": "rancher.socrat.alchemmist.xyz",
            "X-Forwarded-Proto": "https",
        }
        if name.startswith("gateway-"):
            connection = http.client.HTTPSConnection(
                "rancher.socrat.alchemmist.xyz",
                timeout=30,
                context=ssl.create_default_context(),
            )
            redirected = cast("_RedirectableHTTPSConnection", connection)
            redirected._create_connection = (
                lambda _target, timeout, source_address=None, endpoint=endpoint: (
                    socket.create_connection(
                        (endpoint, 443),
                        timeout,
                        source_address=source_address or ("10.250.0.1", 0),
                    )
                )
            )
            try:
                connection.request("GET", "/k8s/clusters/local/v1/nodes", headers=headers)
                response = connection.getresponse()
                if response.status != _HTTP_OK:
                    raise RuntimeError("Rancher API returned HTTP " + str(response.status))
                result = json.load(response)
            finally:
                connection.close()
        else:
            request = urllib.request.Request(
                endpoint + "/k8s/clusters/local/v1/nodes", headers=headers
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.load(response)
        items = cast("_ITEMS", result["data"])
        actual = sorted(_name(node) for node in items)
        print(name, "nodes=" + ",".join(actual), "revision=" + str(result.get("revision")))
        if actual != expected:
            raise RuntimeError("Rancher node list does not match Kubernetes on " + name)


if __name__ == "__main__":
    verify()
