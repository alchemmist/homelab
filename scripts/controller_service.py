"""Private HTTP transports for trusted Socrat controllers; also shipped inline over SSH."""

import ipaddress
import json
import os
import subprocess
import urllib.request

GRAFANA_SERVICE = "kube-prometheus-stack-grafana"
GRAFANA_HOST = GRAFANA_SERVICE + ".cattle-monitoring-system.svc.cluster.local"


LITELLM_HOST = "litellm.llm.svc.cluster.local:4000"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never pass an authenticated request to a second destination."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        """Refuse redirects for both reads and writes."""
        return None


def grafana_transport(cmd: list[str]) -> tuple[str, urllib.request.OpenerDirector]:
    """Use only the monitoring Grafana Service."""
    return _transport(cmd, GRAFANA_SERVICE, GRAFANA_HOST, 80, "Grafana")


def litellm_transport(cmd: list[str]) -> tuple[str, urllib.request.OpenerDirector]:
    """Use only the internal LiteLLM Service."""
    return _transport([*cmd, "-n", "llm"], "litellm", LITELLM_HOST.split(":")[0], 4000, "LiteLLM")


def _transport(
    cmd: list[str], service: str, host: str, port: int, label: str
) -> tuple[str, urllib.request.OpenerDirector]:
    """Verify DNS against the caller's Kubernetes context before loading credentials."""
    spec = json.loads(
        subprocess.check_output(
            [*cmd, "get", "svc", service, "-o", "json"],
            timeout=12,
            stderr=subprocess.DEVNULL,
        )
    )["spec"]
    if spec.get("type") != "ClusterIP" or not any(
        p["port"] == port and p["protocol"] == "TCP" for p in spec["ports"]
    ):
        raise ValueError(f"Unexpected {label} Service")
    answers = subprocess.check_output(
        [
            "dig",
            "+short",
            "+nosearch",
            "+time=2",
            "+tries=1",
            "@10.43.0.10",
            host + ".",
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
        raise ValueError(f"Unverified {label} DNS answer")
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
    return "http://" + answers[0] + ("" if port == 80 else f":{port}"), opener
