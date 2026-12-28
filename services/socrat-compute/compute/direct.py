"""Dependency-free client for trusted CI runners. Never import repository code."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from typing import override
else:

    def override(method: object) -> object:
        """Keep the standalone client compatible with Python 3.11."""
        return method


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent forwarding the bearer token to a redirect target."""

    @override
    def redirect_request(self, *_args: object) -> None:
        """Reject every redirect by returning no replacement request."""


def run(
    origin: str, token: str, payload: dict[str, str | None], timeout: float
) -> dict[str, object]:
    """Submit a job and wait for its matching result within the deadline."""
    url = urllib.parse.urlsplit(origin)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or not token
        or timeout <= 0
    ):
        msg = "Expected HTTPS origin, credential and positive timeout"
        raise ValueError(msg)
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout

    def request(
        method: str, path: str = "", data: dict[str, str | None] | None = None
    ) -> dict[str, object]:
        remaining = deadline - time.monotonic()
        if method != "DELETE" and remaining <= 0:
            raise TimeoutError
        req = urllib.request.Request(
            f"https://{url.netloc}/v1/jobs{path}",
            method=method,
            data=json.dumps(data).encode() if data else None,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
            },
        )
        with opener.open(req, timeout=5 if method == "DELETE" else min(15, remaining)) as res:
            return cast("dict[str, object]", json.loads(res.read(262144)))

    job = cast("str", request("POST", data=payload)["id"])
    if not re.fullmatch("sc-[0-9a-f]{32}", job):
        msg = "Invalid job ID"
        raise ValueError(msg)
    sys.stdout.write(job + "\n")
    sys.stdout.flush()
    try:
        while True:
            row = request("GET", "/" + job)
            if row["id"] != job or any(
                row[k] != payload.get(k) for k in ("revision", "key", "template")
            ):
                msg = "Mismatched job"
                raise ValueError(msg)
            if row["result"] is not None:
                result = cast("dict[str, object]", row["result"])
                if (
                    result["reportVersion"] != 0
                    or result["status"]
                    != {
                        "passed": "passed",
                        "failed": "failed",
                        "error": "failed",
                        "cancelled": "cancelled",
                    }[cast("str", row["state"])]
                ):
                    msg = "Inconsistent job outcome"
                    raise ValueError(msg)
                return result
            time.sleep(min(2, max(0, deadline - time.monotonic())))
    except (TimeoutError, KeyboardInterrupt):
        request("DELETE", "/" + job)
        raise


def action(env: Mapping[str, str]) -> dict[str, object]:
    """Run the configured job only for a protected branch push."""
    if (
        env["GITHUB_EVENT_NAME"] != "push"
        or env["GITHUB_REF_PROTECTED"] != "true"
        or not env["GITHUB_REF"].startswith("refs/heads/")
    ):
        msg = "Only protected branch pushes are supported"
        raise ValueError(msg)
    key = "github:" + ":".join(
        env[k]
        for k in (
            "GITHUB_REPOSITORY_ID",
            "GITHUB_RUN_ID",
            "GITHUB_RUN_ATTEMPT",
            "GITHUB_JOB",
        )
    )
    return run(
        env["COMPUTE_URL"],
        env["COMPUTE_TOKEN"],
        {
            "template": env["COMPUTE_TEMPLATE"],
            "revision": env["COMPUTE_REVISION"],
            "base": env.get("COMPUTE_BASE") or None,
            "key": key,
        },
        int(env["COMPUTE_TIMEOUT"]),
    )


def _action_result() -> dict[str, object]:
    """Expose only the failure type, never the request or credentials."""
    try:
        return action(os.environ)
    except (Exception, KeyboardInterrupt) as exc:
        raise RuntimeError(type(exc).__name__) from exc


if __name__ == "__main__":
    try:
        out = _action_result()
    except RuntimeError as error:
        out = {
            "reportVersion": 0,
            "status": "failed",
            "failureKind": "infrastructure",
            "summary": f"Compute request failed: {error}",
        }
    target = Path("reports/compute.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(out))
    sys.exit(0 if out["status"] == "passed" else 1 if out.get("failureKind") == "quality" else 2)
