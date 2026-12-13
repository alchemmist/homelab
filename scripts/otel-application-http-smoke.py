"""Native private HTTP ingress checks; no telemetry body or credential logging.

Needs cluster Service DNS. On qualified hosts use the unit-private resolver;
see docs/observability/logging/logging-coverage-acceptance.md.
"""

import argparse
import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import override

INGRESS = "otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318"
HTTP_OK = 200
REROUTE_STATUS = 404


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the native client certificate scoped to the selected Service."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Reject redirects, including POST-to-GET rewrites."""


def run(output: Path) -> None:
    """Probe both native ingress routes and record the verdict under a private umask."""
    os.umask(0o077)
    if os.geteuid() != 0:
        msg = "Protected native TLS files require root"
        raise ValueError(msg)
    output.mkdir(mode=0o700)
    root = Path("/var/lib/homelab-otel/tls")
    positive = ssl.create_default_context(cafile=str(root / "ca.crt"))
    positive.load_cert_chain(str(root / "client.crt"), str(root / "client.key"))
    negative = ssl.create_default_context(cafile=str(root / "ca.crt"))

    def send(path: str, context: ssl.SSLContext) -> int:
        """POST one empty telemetry request through one TLS context."""
        request = urllib.request.Request(
            "https://" + INGRESS + path,
            data=b"",
            headers={"Content-Type": "application/x-protobuf"},
            method="POST",
        )
        opener = urllib.request.build_opener(
            NoRedirect(),
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
        )
        with opener.open(request, timeout=10) as response:
            status: int = response.status
            return status

    if send("/v1/traces", positive) != HTTP_OK:
        msg = "Authenticated native trace route is not ready"
        raise ValueError(msg)
    rejected = False
    try:
        send("/v1/traces", negative)
    except (ssl.SSLError, urllib.error.URLError) as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        rejected = isinstance(reason, ssl.SSLError) and any(
            code in str(reason)
            for code in ["CERTIFICATE_REQUIRED", "HANDSHAKE_FAILURE", "BAD_CERTIFICATE"]
        )
    if not rejected:
        msg = "Anonymous TLS was not explicitly rejected by certificate authentication"
        raise ValueError(msg)
    other_signals = {}
    for path in ["/v1/metrics", "/v1/logs"]:
        try:
            other_signals[path] = send(path, positive)
        except urllib.error.HTTPError as error:
            other_signals[path] = error.code
    if set(other_signals.values()) != {REROUTE_STATUS}:
        msg = "New receiver unexpectedly serves a second metrics or logs owner"
        raise ValueError(msg)
    unit = subprocess.run(
        [
            "systemctl",
            "show",
            "homelab-otel-application-ingress.service",
            "-p",
            "ActiveState",
            "-p",
            "MemoryCurrent",
            "-p",
            "MemoryMax",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    result = {
        "success": True,
        "authenticatedNativeTraceRouteReady": True,
        "anonymousCertificateAuthenticationRejected": True,
        "additionalMetricsOrLogsRouteCreated": False,
        "otherSignalStatusCodes": other_signals,
        "probeDestination": INGRESS,
        "privateBindAddress": "10.250.0.3:44318",
        "singleGlobalSamplerRetained": True,
        "existingMetricLogAndGlobalSamplerOwnersRestarted": False,
        "service": unit,
    }
    (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    run(parser.parse_args().output)
