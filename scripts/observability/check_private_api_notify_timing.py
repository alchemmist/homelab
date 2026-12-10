"""Read only effective monitoring timers. Never print Alertmanager receiver configuration."""

import json
import subprocess as sp
from typing import cast

import yaml

BASE = "/api/v1/namespaces/cattle-monitoring-system/services/http:kube-prometheus-stack-"


REQUEST_TIMEOUT_SECONDS = 9
AM_STATUS_PATH = "alertmanager:9093/proxy/api/v2/status"
PROM_CONFIG_PATH = "prometheus:9090/proxy/api/v1/status/config"
EXPECTED_RECEIVER = "socrat-bot"
ROUTE_KEYS = ("group_by", "group_wait", "group_interval", "repeat_interval")


def get(path: str) -> "dict[str, object]":
    """Read one raw monitoring API document read-only."""
    p = sp.run(
        [
            "kubectl",
            "--context",
            "Socrat",
            "--request-timeout=6s",
            "get",
            "--raw",
            BASE + path,
        ],
        capture_output=True,
        timeout=REQUEST_TIMEOUT_SECONDS,
        check=False,
    )
    if p.returncode:
        read_failed = "Monitoring config read failed"
        raise SystemExit(read_failed)
    return cast("dict[str, object]", json.loads(p.stdout))


def main() -> None:
    """Print only the effective timer budget; never receiver configuration."""
    am = get(AM_STATUS_PATH)
    prom = get(PROM_CONFIG_PATH)
    try:
        am_config = cast("dict[str, str]", am["config"])
        route = cast("dict[str, object]", yaml.safe_load(am_config["original"])["route"])
        prom_data = cast("dict[str, str]", prom["data"])
        yaml_config = cast("dict[str, object]", yaml.safe_load(prom_data["yaml"]))
        globals_ = cast("dict[str, object]", yaml_config["global"])
        ev = globals_["evaluation_interval"]
    except (KeyError, TypeError, yaml.YAMLError):
        unexpected = "Unexpected monitoring configuration shape"
        raise SystemExit(unexpected) from None
    if route.get("routes") or route.get("receiver") != EXPECTED_RECEIVER:
        drifted = "Route changed; review effective matching before budgeting"
        raise SystemExit(drifted)
    print(
        json.dumps(
            {
                "evaluation_interval": ev,
                **{key: route[key] for key in ROUTE_KEYS},
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
