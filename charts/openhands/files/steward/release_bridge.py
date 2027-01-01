"""Authenticated, serial release and mutation ticks."""

import hmac
import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

if TYPE_CHECKING:
    from charts.openhands.files.steward import publisher as pub
else:
    import publisher as pub

NoRedirect, api, check = pub.NoRedirect, pub.api, pub.check
type Doc = dict[str, object]
MAX_BODY = 250000


def doc(value: object) -> Doc:
    """Require an object at a JSON document boundary."""
    if not isinstance(value, dict):
        raise TypeError(type(value))
    return value


def rows(value: object) -> list[Doc]:
    """Require a sequence of object records."""
    if not isinstance(value, list):
        raise TypeError(type(value))
    return [doc(row) for row in value]


CLOCK = "issues/853"
MAX_PUBLISH_ATTEMPTS = 3
CONTROL_PORT = 8091


def release_jobs(run: int) -> list[Doc]:
    """Require complete, consistently sized pages before a publication retry."""
    jobs: list[Doc] = []
    total = None
    for page in range(1, 11):
        data = api(f"actions/runs/{run}/jobs?per_page=100&page={page}")
        if total is None:
            total = cast("int", data["total_count"])
        batch = rows(data["jobs"])
        check(
            data["total_count"] == total
            and len(batch) == min(100, total - (page - 1) * 100)
        )
        jobs.extend(batch)
        if total <= page * 100:
            return jobs
    msg = "Release job limit exceeded"
    raise ValueError(msg)


def clock_control(run: Doc) -> Doc | None:
    """Ask the protected executor to recheck one specific main run and attempt."""
    if run.get("head_branch") != "main" or run.get("event") not in (
        "repository_dispatch",
        "workflow_dispatch",
    ):
        return None
    failed = run["status"] == "completed" and run["conclusion"] == "failure"
    if not (failed and cast("int", run["run_attempt"]) < MAX_PUBLISH_ATTEMPTS):
        return None
    jobs = release_jobs(cast("int", run["id"]))
    results = {str(job["name"]): job["conclusion"] for job in jobs}
    if results.get("Admission: admitted") != "success":
        return None
    failures = [
        job
        for job in jobs
        if job["conclusion"]
        in ("failure", "timed_out", "startup_failure", "action_required", "stale")
    ]
    if (
        results.get("qg-verified") == results.get("candidate") == "success"
        and len(failures) == 1
        and failures[0]["name"] == "publish"
        and failures[0]["conclusion"] == "failure"
        and any(
            step["name"] == "Transient registry failure"
            and step["conclusion"] == "failure"
            for step in rows(failures[0].get("steps", []))
        )
        and failures[0]["run_attempt"] == run["run_attempt"]
    ):
        operation = "retry-publish"
    else:
        return None
    payload = {
        "operation": operation,
        "run": run["id"],
        "attempt": run["run_attempt"],
        "sha": run["head_sha"],
    }
    api(
        "dispatches",
        {"event_type": "monori-release-control", "client_payload": payload},
        "POST",
    )
    return {"idle": True, "reason": operation, "run": run["id"]}


def release_clock() -> Doc:
    """Only read main after proving all Release runs terminal, including timer waits."""
    page_size = 100
    path = f"actions/workflows/github-release.yml/runs?per_page={page_size}"
    page = api(path)
    runs = rows(page["workflow_runs"])
    for run in runs:
        if run["status"] != "completed":
            return {"idle": True, "reason": "active", "run": run["id"]}
    if len(runs) == page_size:
        for status in ("requested", "pending", "queued", "waiting", "in_progress"):
            if api(path + "&status=" + status)["total_count"] != 0:
                return {"idle": True, "reason": "active"}
    if runs and (control_request := clock_control(runs[0])):
        return control_request
    return request_release(path, runs)


def request_release(path: str, runs: list[Doc]) -> Doc:
    """Dispatch only an unattempted main and store a receipt after GitHub accepts it."""
    branch = api("branches/main")
    sha = str(doc(branch["commit"])["sha"])
    check(branch["protected"] is True and re.fullmatch("[0-9a-f]{40}", sha) is not None)
    if any(r["head_sha"] == sha and r["conclusion"] != "skipped" for r in runs):
        return {"idle": True, "reason": "already-attempted"}
    clock = api(CLOCK)
    check(
        clock["title"] in ("Release clock heartbeat", "Release dashboard")
        and clock["state"] == "open"
    )
    text = f"Release dispatch accepted for main {sha}."
    if clock["body"] == text:
        return {"idle": True, "reason": "already-requested"}
    hotfix = api("actions/workflows/hotfix.yml/runs?branch=main&per_page=100")
    if any(item["status"] != "completed" for item in rows(hotfix["workflow_runs"])):
        return {"idle": True, "reason": "active-hotfix"}
    if api(path)["workflow_runs"] != runs:
        return {"idle": True, "reason": "runs-changed"}
    api("dispatches", {"event_type": "monori-release"}, "POST")
    api(CLOCK, {"body": text}, "PATCH")
    return {"idle": False, "requested": sha}


def control(path: str, data: Doc) -> Doc:
    """Accept only known scheduler requests."""
    if path == "/clock":
        return release_clock()
    check(path in ("/mutation/tick", "/mutation/health"))
    if TYPE_CHECKING:
        from charts.openhands.files.steward.mutation_bridge import (
            control as mutation_control,
        )
    else:
        from mutation_bridge import control as mutation_control
    return mutation_control(path, data)


class Handler(BaseHTTPRequestHandler):
    """Authenticate n8n before handling a tick."""

    @override
    def log_message(self, *args: object) -> None:
        """Never log request bodies or authentication material."""

    def do_POST(self) -> None:
        """Fail closed and return only bounded operational errors."""
        try:
            self.connection.settimeout(10)
            n = int(self.headers["Content-Length"])
            check(not self.headers.get("Transfer-Encoding") and 0 < n <= MAX_BODY)
            data = json.loads(self.rfile.read(n))
            check(
                hmac.compare_digest(
                    self.headers.get("X-Release-Key", ""),
                    Path("/control/key").read_text().strip(),
                )
            )
            result = control(self.path, data)
            status = 200
        except Exception as exc:
            status = 422 if isinstance(exc, (ValueError, KeyError, TypeError)) else 503
            result = {
                "error": type(exc).__name__,
                "upstream": getattr(exc, "code", None),
            }
        print(
            cast("HTTPServer", self.server).server_port,
            status,
            result.get("error", "ok"),
            result.get("upstream"),
            flush=True,
        )
        raw = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", CONTROL_PORT), Handler).serve_forever()
