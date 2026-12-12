"""Bounded passive textfile probe; no collector, service or alert configuration edits."""

import argparse
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlencode

FRESHNESS_WINDOW_SECONDS = 60
OBSERVE_BUDGET_SECONDS = 540
POLL_INTERVAL_SECONDS = 3
HOLD_SECONDS = 120

DIRECTORY = Path("/var/lib/node_exporter/textfile_collector")
METRIC = "socrat_private_api_textfile_canary"
API = (
    "/api/v1/namespaces/cattle-monitoring-system/services/"
    "http:kube-prometheus-stack-prometheus:9090/proxy/api/v1/query"
)


def valid(token: str) -> str:
    """Validate the reviewed trial-id shape."""
    if not re.fullmatch("[a-f0-9]{32}", token):
        msg = "INVALID_TRIAL_ID"
        raise ValueError(msg)
    return token


def publish(directory: Path, token: str, hold: "Callable[[float], None]" = time.sleep) -> None:
    """Hold one hard-linked canary file for the reviewed window."""
    name = directory / f"private-api-canary-{valid(token)}.prom"
    value = f'{METRIC}{{region="home",trial="{token}"}} 1\n'
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".private-api-canary-") as tmp:
        tmp.write(value.encode())
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.fsync(tmp.fileno())
        os.link(tmp.name, name)
        try:
            hold(HOLD_SECONDS)
        finally:
            if not os.path.samefile(tmp.name, name):
                msg = "CANARY_FILE_REPLACED"
                raise ValueError(msg)
            name.unlink()


def query(expr: str) -> "list[Mapping[str, object]]":
    """Run one raw PromQL query through the reviewed kubectl proxy path."""
    data = json.loads(
        subprocess.check_output(
            [
                "kubectl",
                "--context",
                "Socrat",
                "--request-timeout=6s",
                "get",
                "--raw",
                API + "?" + urlencode({"query": expr}),
            ],
            timeout=9,
        )
    )
    if data["status"] != "success" or data["data"]["resultType"] != "vector":
        msg = "INVALID_PROMETHEUS_RESPONSE"
        raise ValueError(msg)
    return cast("list[Mapping[str, object]]", data["data"]["result"])


def observe(token: str) -> None:
    """Observe one bounded publish/withdraw transition of the canary series.

    Disappearance during a scrape outage does not establish withdrawal, so the
    withdraw check requires a fresh scrape health sample first.
    """
    expr = f'{METRIC}{{trial="{valid(token)}"}}'
    host = 'node_uname_info{nodename="socrat-0",job="node-exporter"}'

    def source(row: "Mapping[str, object]") -> "dict[str, object]":
        metric = cast("Mapping[str, object]", row["metric"])
        return {k: metric[k] for k in ("instance", "job", "namespace", "service")}

    baseline = query(host)
    if len(baseline) != 1 or query(expr):
        msg = "EXPECTED_UNIQUE_HOME_AND_ABSENT_CANARY"
        raise ValueError(msg)
    print("Baseline absent. Start the Home publisher now.", flush=True)
    seen = False
    end = time.monotonic() + OBSERVE_BUDGET_SECONDS
    while time.monotonic() < end:
        rows = query(expr)
        if len(rows) > 1:
            msg = "DUPLICATE_CANARY"
            raise ValueError(msg)
        if rows:
            if (
                cast("Mapping[str, object]", rows[0]["metric"]).get("region") != "home"
                or float(cast("str", cast("list[object]", rows[0]["value"])[1])) != 1
                or source(rows[0]) != source(baseline[0])
            ):
                msg = "UNEXPECTED_CANARY_SOURCE"
                raise ValueError(msg)
            if not seen:
                print("One matching Home canary series observed.", flush=True)
            seen = True
        elif seen:
            health = query('time()-timestamp(node_textfile_scrape_error{job="node-exporter"} == 0)')
            fresh = [
                r
                for r in health
                if source(r) == source(baseline[0])
                and 0
                <= float(cast("str", cast("list[object]", r["value"])[1]))
                < FRESHNESS_WINDOW_SECONDS
            ]
            if len(fresh) != 1:
                msg = "HOME_TEXTFILE_SOURCE_NOT_FRESH"
                raise ValueError(msg)
            print("Canary absent; Home textfile source still fresh.")
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    msg = "CANARY_TRANSITION_NOT_CONFIRMED"
    raise TimeoutError(msg)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("id", "publish", "observe"))
    p.add_argument("token", nargs="?")
    a = p.parse_args()
    if a.action == "id":
        print(secrets.token_hex(16))
    elif not a.token:
        p.error("trial ID required")
    elif a.action == "publish":
        publish(DIRECTORY, a.token)
    else:
        observe(a.token)
