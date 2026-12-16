"""Check only the fixed public service VPN bootstrap TLS path, never a subscription."""

import json
import socket
import ssl
import time
from datetime import UTC, datetime

HOST = "vpn.alchemmist.xyz"
ADDRESS = "91.189.82.238"
PORT = 443
TIMEOUT = 8


def probe() -> dict[str, str | int]:
    """Stop at the first failed phase and emit only timings and bounded classifications."""
    report: dict[str, str | int] = {"started_at": datetime.now(UTC).isoformat()}
    phase = "dns"
    started = time.monotonic()
    try:
        answers = socket.getaddrinfo(HOST, PORT, socket.AF_INET, socket.SOCK_STREAM)
        if {address[0] for *_, address in answers} != {ADDRESS}:
            return {**report, "outcome": "unexpected_ipv4"}
        report["dns_ms"] = round((time.monotonic() - started) * 1000)
        phase = "trust_store"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        phase = "tcp"
        started = time.monotonic()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stream:
            stream.settimeout(TIMEOUT)
            stream.connect((ADDRESS, PORT))
            report["tcp_ms"] = round((time.monotonic() - started) * 1000)
            phase = "tls"
            started = time.monotonic()
            with context.wrap_socket(stream, server_hostname=HOST):
                report["tls_ms"] = round((time.monotonic() - started) * 1000)
                report["outcome"] = "verified_tls"
    except ssl.SSLCertVerificationError:
        report["outcome"] = "certificate_rejected"
    except TimeoutError:
        report["outcome"] = f"{phase}_timeout"
    except OSError:
        report["outcome"] = f"{phase}_error"
    return report


if __name__ == "__main__":
    result = probe()
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["outcome"] == "verified_tls" else 1)
