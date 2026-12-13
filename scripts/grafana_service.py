"""Private Grafana transport for trusted Socrat controllers; also shipped inline over SSH."""

import ipaddress
import json
import os
import subprocess
import urllib.request

GRAFANA_SERVICE = "kube-prometheus-stack-grafana"
GRAFANA_HOST = GRAFANA_SERVICE + ".cattle-monitoring-system.svc.cluster.local"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never pass an authenticated request to a second destination."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        """Refuse redirects for both reads and writes."""
        return None


def grafana_transport(cmd: list[str]) -> tuple[str, urllib.request.OpenerDirector]:
    """Verify DNS against the caller's Kubernetes context before loading credentials."""
    spec = json.loads(
        subprocess.check_output(
            [*cmd, "get", "svc", GRAFANA_SERVICE, "-o", "json"],
            timeout=12,
            stderr=subprocess.DEVNULL,
        )
    )["spec"]
    if spec.get("type") != "ClusterIP" or not any(
        p["port"] == 80 and p["protocol"] == "TCP" for p in spec["ports"]
    ):
        raise ValueError("Unexpected Grafana Service")
    answers = subprocess.check_output(
        [
            "dig",
            "+short",
            "+nosearch",
            "+time=2",
            "+tries=1",
            "@10.43.0.10",
            GRAFANA_HOST + ".",
            "A",
        ],
        env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
        text=True,
        timeout=5,
    ).split()
    if (
        len(answers) != 1
        or answers[0] != spec["clusterIP"]
        or ipaddress.IPv4Address(answers[0]) not in ipaddress.IPv4Network("10.43.0.0/16")
    ):
        raise ValueError("Unverified Grafana DNS answer")
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
    return "http://" + answers[0], opener
