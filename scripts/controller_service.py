"""Private HTTP transports for trusted Socrat controllers; also shipped inline over SSH."""

import ipaddress
import json
import os
import subprocess
import urllib.error
import urllib.request
from http import HTTPStatus
from typing import override

HTTP_PORT = 80
GRAFANA_SERVICE = "kube-prometheus-stack-grafana"
GRAFANA_HOST = GRAFANA_SERVICE + ".cattle-monitoring-system.svc.cluster.local"


LITELLM_HOST = "litellm.llm.svc.cluster.local:4000"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never pass an authenticated request to a second destination."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse redirects for both reads and writes."""


def grafana_transport(
    cmd: list[str], *, port_name: str | None = None
) -> tuple[str, urllib.request.OpenerDirector]:
    """Use only the monitoring Grafana Service."""
    return _transport(cmd, GRAFANA_SERVICE, GRAFANA_HOST, HTTP_PORT, "Grafana", port_name)


def litellm_transport(cmd: list[str]) -> tuple[str, urllib.request.OpenerDirector]:
    """Use only the internal LiteLLM Service."""
    return _transport(
        [*cmd, "-n", "llm"], "litellm", LITELLM_HOST.split(":", 1)[0], 4000, "LiteLLM"
    )


def check_litellm_route(origin: str, opener: urllib.request.OpenerDirector) -> None:
    """Verify anonymous rejection without accessing a Secret or generating a key."""
    request = urllib.request.Request(origin + "/v1/models", headers={"Host": LITELLM_HOST})
    try:
        with opener.open(request, timeout=8):
            pass
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == HTTPStatus.UNAUTHORIZED:
            return
    msg = "Expected LiteLLM to reject the anonymous models request with HTTP 401"
    raise RuntimeError(msg)


def _transport(
    cmd: list[str], service: str, host: str, port: int, label: str, port_name: str | None = None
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
        p["port"] == port
        and p["protocol"] == "TCP"
        and (port_name is None or p.get("name") == port_name)
        for p in spec["ports"]
    ):
        msg = f"Unexpected {label} Service"
        raise ValueError(msg)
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
        msg = f"Unverified {label} DNS answer"
        raise ValueError(msg)
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
    return "http://" + answers[0] + ("" if port == HTTP_PORT else f":{port}"), opener
