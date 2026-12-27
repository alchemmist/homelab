"""Dependency-free client for trusted CI runners. Never import repository code."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def run(origin, token, payload, timeout):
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
        raise ValueError("Expected HTTPS origin, credential and positive timeout")
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout

    def request(method, path="", data=None):
        remaining = deadline - time.monotonic()
        if method != "DELETE" and remaining <= 0:
            raise TimeoutError
        req = urllib.request.Request(
            origin.rstrip("/") + "/v1/jobs" + path,
            method=method,
            data=json.dumps(data).encode() if data else None,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token,
            },
        )
        with opener.open(
            req, timeout=5 if method == "DELETE" else min(15, remaining)
        ) as res:
            return json.loads(res.read(262144))

    job = request("POST", data=payload)["id"]
    if not re.fullmatch("sc-[0-9a-f]{32}", job):
        raise ValueError("Invalid job ID")
    print(job, flush=True)
    try:
        while True:
            row = request("GET", "/" + job)
            if row["id"] != job or any(
                row[k] != payload.get(k) for k in ("revision", "key", "template")
            ):
                raise ValueError("Mismatched job")
            if row["result"] is not None:
                result = row["result"]
                if (
                    result["reportVersion"] != 0
                    or result["status"]
                    != {
                        "passed": "passed",
                        "failed": "failed",
                        "error": "failed",
                        "cancelled": "cancelled",
                    }[row["state"]]
                ):
                    raise ValueError("Inconsistent job outcome")
                return result
            time.sleep(min(2, max(0, deadline - time.monotonic())))
    except (TimeoutError, KeyboardInterrupt):
        request("DELETE", "/" + job)
        raise


def action(env):
    if (
        env["GITHUB_EVENT_NAME"] != "push"
        or env["GITHUB_REF_PROTECTED"] != "true"
        or not env["GITHUB_REF"].startswith("refs/heads/")
    ):
        raise ValueError("Only protected branch pushes are supported")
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
        dict(
            template=env["COMPUTE_TEMPLATE"],
            revision=env["COMPUTE_REVISION"],
            base=env.get("COMPUTE_BASE") or None,
            key=key,
        ),
        int(env["COMPUTE_TIMEOUT"]),
    )


if __name__ == "__main__":
    try:
        out = action(os.environ)
    except (Exception, KeyboardInterrupt) as exc:
        out = {
            "reportVersion": 0,
            "status": "failed",
            "failureKind": "infrastructure",
            "summary": "Compute request failed: " + type(exc).__name__,
        }
    target = Path("reports/compute.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(out))
    sys.exit(
        0
        if out["status"] == "passed"
        else 1
        if out.get("failureKind") == "quality"
        else 2
    )
