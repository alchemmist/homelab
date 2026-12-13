"""Redeliver GitHub App webhook deliveries that never got a response.

GitHub tries a webhook once. PR-Agent only starts a review from pull_request
opened/synchronize, so a timed-out delivery drops the review. Failed deliveries
that share a guid are retried until one of them succeeds, at most three times.
"""

import http.client
import json
import os
import socket
import time
from datetime import UTC, datetime
from typing import cast

import jwt

API = "https://api.github.com"
INTERESTING = {
    ("pull_request", "opened"),
    ("pull_request", "reopened"),
    ("pull_request", "ready_for_review"),
    ("pull_request", "synchronize"),
    ("issue_comment", "created"),
}
MAX_ATTEMPTS = 3
MIN_AGE_SECONDS = 60
LOOKBACK = 300
HTTP_OK = 200
HTTP_REDIRECT = 300


def token() -> str:
    """Mint one short-lived GitHub App JSON Web Token bound to the app id."""
    now = int(time.time())
    return jwt.encode(
        {
            "iat": now - 60,
            "exp": now + 540,
            "iss": os.environ["GITHUB__APP_ID"].strip(),
        },
        os.environ["GITHUB__PRIVATE_KEY"],
        algorithm="RS256",
    )


def request(method: str, path: str, bearer: str) -> object:
    """Deliver one GitHub App request, TLS-verified, never redirecting with the bearer."""
    if not path.startswith("/app/hook/deliveries") or "\r" in path or "\n" in path:
        message = "Only GitHub App delivery paths are allowed"
        raise ValueError(message)
    connection = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        connection.request(
            method,
            path,
            headers={
                "Authorization": f"Bearer {bearer}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "pr-agent-webhook-redelivery",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        response = connection.getresponse()
        if not HTTP_OK <= response.status < HTTP_REDIRECT:
            message = f"GitHub delivery request failed: HTTP {response.status}"
            raise RuntimeError(message)
        raw = response.read()
        return json.loads(raw) if raw else None
    finally:
        connection.close()


def main() -> None:
    """Redeliver reviewed webhook deliveries, retrying only the read.

    Only the read is retried and only on transient resolver
    failures; a POST is never replayed.
    """
    bearer = token()
    deliveries: object = None
    for delay in (1, 3, 7, None):
        try:
            deliveries = request(
                "GET", f"/app/hook/deliveries?per_page={LOOKBACK}", bearer
            )
            break
        except socket.gaierror as exc:
            if exc.errno != socket.EAI_AGAIN or delay is None:
                raise
            time.sleep(cast("float", delay))
    if not isinstance(deliveries, list) or not all(
        isinstance(item, dict) for item in deliveries
    ):
        message = "Expected a GitHub webhook delivery array"
        raise ValueError(message)
    grouped: dict[str, list[dict[str, object]]] = {}
    for delivery in cast("list[dict[str, object]]", deliveries):
        guid = cast("str", delivery.get("guid")) or str(delivery["id"])
        grouped.setdefault(guid, []).append(delivery)

    now = datetime.now(UTC)
    retried = 0
    for guid, attempts in grouped.items():
        if any(item.get("status") == "OK" for item in attempts):
            continue
        latest = max(
            attempts, key=lambda item: cast("str", item.get("delivered_at") or "")
        )
        kind = (latest.get("event"), latest.get("action"))
        if kind not in INTERESTING or len(attempts) >= MAX_ATTEMPTS:
            continue
        delivered = datetime.fromisoformat(cast("str", latest["delivered_at"]))
        if (now - delivered).total_seconds() < MIN_AGE_SECONDS:
            continue
        request("POST", f"/app/hook/deliveries/{latest['id']}/attempts", bearer)
        retried += 1
        print(f"redelivered {kind[0]} {kind[1]} delivery {latest['id']} guid {guid}")
    print(f"redelivered {retried}")


if __name__ == "__main__":
    main()
