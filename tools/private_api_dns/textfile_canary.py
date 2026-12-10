"""Bounded passive textfile probe; no collector, service or alert configuration edits."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
from urllib.parse import urlencode

DIRECTORY = Path("/var/lib/node_exporter/textfile_collector")
METRIC = "socrat_private_api_textfile_canary"
API = "/api/v1/namespaces/cattle-monitoring-system/services/http:kube-prometheus-stack-prometheus:9090/proxy/api/v1/query"


def valid(token):
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("INVALID_TRIAL_ID")
    return token


def publish(directory, token, hold=time.sleep):
    name = directory / f"private-api-canary-{valid(token)}.prom"
    value = f'{METRIC}{{region="home",trial="{token}"}} 1\n'
    with tempfile.NamedTemporaryFile(
        dir=directory, prefix=".private-api-canary-"
    ) as tmp:
        tmp.write(value.encode())
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.fsync(tmp.fileno())
        os.link(tmp.name, name)
        try:
            hold(120)
        finally:
            if not os.path.samefile(tmp.name, name):
                raise ValueError("CANARY_FILE_REPLACED")
            name.unlink()


def query(expr):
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
        raise ValueError("INVALID_PROMETHEUS_RESPONSE")
    return data["data"]["result"]


def observe(token):
    expr = f'{METRIC}{{trial="{valid(token)}"}}'
    host = 'node_uname_info{nodename="socrat-0",job="node-exporter"}'

    def source(row):
        return {
            k: row["metric"][k] for k in ("instance", "job", "namespace", "service")
        }

    baseline = query(host)
    if len(baseline) != 1 or query(expr):
        raise ValueError("EXPECTED_UNIQUE_HOME_AND_ABSENT_CANARY")
    print("Baseline absent. Start the Home publisher now.", flush=True)
    seen = False
    end = time.monotonic() + 540
    while time.monotonic() < end:
        rows = query(expr)
        if len(rows) > 1:
            raise ValueError("DUPLICATE_CANARY")
        if rows:
            if (
                source(rows[0]) != source(baseline[0])
                or rows[0]["metric"].get("region") != "home"
                or float(rows[0]["value"][1]) != 1
            ):
                raise ValueError("UNEXPECTED_CANARY_SOURCE")
            if not seen:
                print("One matching Home canary series observed.", flush=True)
            seen = True
        elif seen:
            # Disappearance during a scrape outage does not establish withdrawal.
            health = query(
                'time()-timestamp(node_textfile_scrape_error{job="node-exporter"} == 0)'
            )
            fresh = [
                r
                for r in health
                if source(r) == source(baseline[0]) and 0 <= float(r["value"][1]) < 60
            ]
            if len(fresh) != 1:
                raise ValueError("HOME_TEXTFILE_SOURCE_NOT_FRESH")
            print("Canary absent; Home textfile source still fresh.")
            return
        time.sleep(3)
    raise TimeoutError("CANARY_TRANSITION_NOT_CONFIRMED")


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
