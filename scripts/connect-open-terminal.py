"""Create an Open WebUI terminal session token for a given admin user."""

import argparse
import base64
import getpass
import ipaddress
import json
import os
import subprocess
import urllib.request
from collections.abc import Callable
from http import HTTPStatus
from typing import cast, override

HTTP_OK = int(HTTPStatus.OK)
HEALTH_BODY_LIMIT = 4096
SERVICE = "open-webui.llm.svc.cluster.local"
PORT = 8080


def kubectl(*argv: str) -> str:
    """Perform the kubectl operation."""
    return subprocess.check_output(["kubectl", "-n", "llm", *argv], text=True, timeout=12)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the admin credentials and terminal key on the verified route."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Reject redirects, including POST-to-GET rewrites."""
        return None


def resolve_service() -> str:
    """Check the controller's cluster DNS answer against the current WebUI Service."""
    spec = json.loads(kubectl("get", "svc", "open-webui", "-o", "json"))["spec"]
    if spec.get("type") != "ClusterIP" or not any(
        port["port"] == PORT and port["protocol"] == "TCP" for port in spec["ports"]
    ):
        msg = "Unexpected Open WebUI Service"
        raise ValueError(msg)
    rows = subprocess.check_output(
        ["dig", "+short", "+nosearch", "+time=2", "+tries=1", "@10.43.0.10", SERVICE + ".", "A"],
        text=True,
        timeout=5,
        env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
    ).split()
    if (
        len(rows) != 1
        or rows[0] != spec["clusterIP"]
        or ipaddress.IPv4Address(rows[0]) not in ipaddress.IPv4Network("10.43.0.0/16")
    ):
        msg = "Unverified Open WebUI DNS answer"
        raise ValueError(msg)
    return rows[0]


def _configure_terminal(
    request: Callable[[str, dict[str, object] | None, str | None], object],
    session_token: str,
    key: str,
) -> None:
    """Verify and upsert the terminal connection, preserving the admin's settings."""
    connection = {
        "id": "socrat-terminal",
        "name": "Socrat Terminal",
        "url": "http://open-terminal.llm.svc.cluster.local:8000",
        "path": "/openapi.json",
        "key": key,
        "auth_type": "bearer",
        "enabled": True,
        "server_type": "terminal",
        "config": {"access_grants": [], "chat_uploads": "filesystem"},
    }
    config = cast(
        "dict[str, object]",
        request("/api/v1/configs/terminal_servers", None, session_token),
    )
    existing = next(
        (
            c
            for c in cast("list[dict[str, object]]", config["TERMINAL_SERVER_CONNECTIONS"])
            if c.get("id") == connection["id"]
        ),
        None,
    )
    if existing is not None:
        connection = {**existing, "url": connection["url"], "key": key}
        connection["config"] = {
            **cast("dict[str, object]", connection.get("config") or {}),
            "chat_uploads": "filesystem",
        }
    verified = cast(
        "dict[str, object]",
        request("/api/v1/configs/terminal_servers/verify", connection, session_token),
    )
    if not verified["status"]:
        msg = "Terminal verification failed"
        raise RuntimeError(msg)
    config = cast(
        "dict[str, object]",
        request("/api/v1/configs/terminal_servers", None, session_token),
    )
    connections = [
        c
        for c in cast("list[dict[str, object]]", config["TERMINAL_SERVER_CONNECTIONS"])
        if c.get("id") != connection["id"]
    ]
    connections.append(connection)
    request(
        "/api/v1/configs/terminal_servers",
        {"TERMINAL_SERVER_CONNECTIONS": connections},
        session_token,
    )
    visible = cast(
        "list[dict[str, object]]",
        request("/api/v1/terminals/", None, session_token),
    )
    if not any(c["id"] == connection["id"] for c in visible):
        msg = "Connected terminal is not visible to the admin user"
        raise RuntimeError(msg)


def run(admin_email: str | None) -> None:
    """Health-only mode never signs in, reads a Secret or modifies a connection."""
    address = resolve_service()
    base = f"http://{address}:{PORT}"
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))

    def request(
        path: str,
        data: dict[str, object] | None = None,
        token: str | None = None,
    ) -> object:
        """Perform the HTTP request and return its response."""
        headers = {"Host": f"{SERVICE}:{PORT}", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(
            base + path,
            headers=headers,
            data=None if data is None else json.dumps(data).encode(),
        )
        with opener.open(req, timeout=8 if path == "/health" else 60) as response:
            if path == "/health":
                body = response.read(HEALTH_BODY_LIMIT + 1)
                if response.status != HTTP_OK or len(body) > HEALTH_BODY_LIMIT:
                    msg = "Unexpected Open WebUI health response"
                    raise RuntimeError(msg)
                return json.loads(body)
            return json.load(response)

    health = request("/health")
    if not isinstance(health, dict) or health.get("status") is not True:
        msg = "Open WebUI is not healthy"
        raise RuntimeError(msg)
    if admin_email is None:
        print("Open WebUI Service DNS and health verified")
        return
    password = getpass.getpass("Open WebUI password: ")
    if resolve_service() != address:
        msg = "Open WebUI address changed during sign-in prompt"
        raise RuntimeError(msg)
    session = cast(
        "dict[str, object]",
        request("/api/v1/auths/signin", {"email": admin_email, "password": password}),
    )
    secret = cast(
        "dict[str, dict[str, str]]",
        json.loads(kubectl("get", "secret", "open-terminal-api", "-o", "json")),
    )
    key = base64.b64decode(secret["data"]["api-key"]).decode()
    session_token = cast("str", session["token"])
    _configure_terminal(request, session_token, key)
    print("Open Terminal connected; existing access settings and other connections preserved.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--admin-email")
    action.add_argument(
        "--health-only", action="store_true", help="Check DNS and health without admin access"
    )
    run(parser.parse_args().admin_email)
