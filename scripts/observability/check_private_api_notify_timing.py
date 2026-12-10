"""Read only effective monitoring timers. Never print Alertmanager receiver configuration."""

import json
import subprocess

import yaml

BASE = (
    "/api/v1/namespaces/cattle-monitoring-system/services/http:kube-prometheus-stack-"
)


def get(path):
    p = subprocess.run(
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
        timeout=9,
    )
    if p.returncode:
        raise SystemExit("Monitoring config read failed")
    return json.loads(p.stdout)


def main():
    am = get("alertmanager:9093/proxy/api/v2/status")
    prom = get("prometheus:9090/proxy/api/v1/status/config")
    try:
        route = yaml.safe_load(am["config"]["original"])["route"]
        ev = yaml.safe_load(prom["data"]["yaml"])["global"]["evaluation_interval"]
    except (KeyError, TypeError, yaml.YAMLError):
        raise SystemExit("Unexpected monitoring configuration shape") from None
    if route.get("routes") or route.get("receiver") != "socrat-bot":
        raise SystemExit("Route changed; review effective matching before budgeting")
    print(
        json.dumps(
            {
                "evaluation_interval": ev,
                **{
                    k: route[k]
                    for k in (
                        "group_by",
                        "group_wait",
                        "group_interval",
                        "repeat_interval",
                    )
                },
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
