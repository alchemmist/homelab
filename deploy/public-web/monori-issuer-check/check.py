"""Compare only Monori's public discovery and JWKS before selecting a TLS frontend."""

from __future__ import annotations

import argparse
import http.client
import json
import signal
import socket
import ssl
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Final, Protocol, cast

if TYPE_CHECKING:
    from types import FrameType

HOST: Final = "auth.socrat.alchemmist.xyz"
ISSUER: Final = "https://" + HOST + "/application/o/monori/"
BASE: Final = "/application/o/monori/"
LIMIT: Final = 131072
HOME: Final = "traefik.kube-system.svc.cluster.local"
BACK: Final = "authentik-server.identity.svc.cluster.local"

HTTPS_PORT: Final = 443
HTTP_PORT: Final = 80
HTTP_OK: Final = 200
CONNECT_TIMEOUT_SECONDS: Final = 3
APPROVED_JSON_TYPE: Final = "application/json"

DISCOVERY_PATH: Final = BASE + ".well-known/openid-configuration"
JWKS_PATH: Final = BASE + "jwks/"
APPROVED_PATHS: Final = (DISCOVERY_PATH, JWKS_PATH)

DUPLICATE_FIELD: Final = "duplicate field"
UNAPPROVED_PATH: Final = "unapproved path"
NOT_JSON_200: Final = "not-json-200:"
INCOMPLETE_OR_OVERSIZED: Final = "incomplete-or-oversized"
UNEXPECTED_OIDC_ENDPOINTS: Final = "unexpected-oidc-endpoints"
EMPTY_KEY_SET: Final = "empty-key-set"
SAMPLE_TLS: Final = True
SAMPLE_CLEAR: Final = False

JsonDoc = dict[str, object]
Pairs = Sequence[tuple[str, object]]


class Sampler(Protocol):
    """Fetch a discovery document plus key set from one endpoint."""

    def __call__(self, ip: str, tls: bool) -> tuple[JsonDoc, JsonDoc]:
        """Fetch both metadata documents over the requested transport."""
        ...


def unique(pairs: Pairs) -> JsonDoc:
    """Build a dict, refusing a document that repeats any JSON key."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        msg = DUPLICATE_FIELD
        raise ValueError(msg)
    return obj


def fetch(ip: str, path: str, *, tls: bool) -> JsonDoc:
    """Read exactly one approved JSON document over the pinned transport.

    The path allow-list is the only destination the probe will contact; a
    non-200, a non-JSON body or an oversized/incomplete stream fails closed.
    With tls=False the raw socket is reused, so the same object is
    entered and closed twice, exactly as the original nested form did.
    before anything is parsed.
    """
    if path not in APPROVED_PATHS:
        msg = UNAPPROVED_PATH
        raise ValueError(msg)
    with socket.create_connection(
        (ip, HTTPS_PORT if tls else HTTP_PORT), timeout=CONNECT_TIMEOUT_SECONDS
    ) as raw:
        conn = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST) if tls else raw
        with raw, conn:
            scheme = "" if tls else "X-Forwarded-Proto: https\r\n"
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {HOST}\r\n"
                f"{scheme}Accept: application/json\r\n"
                "Accept-Encoding: identity\r\n"
                "Connection: close\r\n\r\n"
            )
            conn.sendall(request.encode("ascii"))
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                if (
                    response.status != HTTP_OK
                    or response.headers.get_content_type() != APPROVED_JSON_TYPE
                ):
                    msg = f"{NOT_JSON_200}{response.status}"
                    raise ValueError(msg)
                body = response.read(LIMIT + 1)
                if len(body) > LIMIT or response.length not in (None, 0):
                    msg = INCOMPLETE_OR_OVERSIZED
                    raise ValueError(msg)
                return cast("JsonDoc", json.loads(body, object_pairs_hook=unique))


def checked_endpoints(config: object) -> None:
    """Require the four pinned OIDC destinations, ignoring other fields.

    The pinned backend follows these metadata URLs; a matching issuer
    alone does not bind the destination of its client-authenticated
    token exchange.
    """
    expected = {
        "issuer": ISSUER,
        "authorization_endpoint": "https://" + HOST + "/application/o/authorize/",
        "token_endpoint": "https://" + HOST + "/application/o/token/",
        "jwks_uri": ISSUER + "jwks/",
    }
    if not isinstance(config, dict) or any(config.get(k) != v for k, v in expected.items()):
        msg = UNEXPECTED_OIDC_ENDPOINTS
        raise ValueError(msg)


def sample(ip: str, tls: bool) -> tuple[JsonDoc, JsonDoc]:
    """Return the discovery document and non-empty key set for one endpoint."""
    config = fetch(ip, DISCOVERY_PATH, tls=tls)
    checked_endpoints(config)
    jwks = fetch(ip, JWKS_PATH, tls=tls)
    if not isinstance(jwks.get("keys"), list) or not jwks["keys"]:
        msg = EMPTY_KEY_SET
        raise ValueError(msg)
    return config, jwks


def native_service(fetch_sample: Sampler = sample) -> bool:
    """Use exactly the trust a direct hostAliases switch would rely on.

    An independently valid HOME after-control is required even on
    rejection.
    """
    before = fetch_sample(HOME, SAMPLE_TLS)
    try:
        direct = fetch_sample(BACK, SAMPLE_TLS)
    finally:
        after = fetch_sample(HOME, SAMPLE_TLS)
    return before == direct == after


def check() -> bool:
    """Confirm the candidate frontend serves the exact reference metadata."""
    reference = sample(HOME, SAMPLE_TLS)
    print("trusted-home-before", flush=True)
    candidate = sample(BACK, SAMPLE_CLEAR)
    print("native-http-metadata-sampled", flush=True)
    return reference == candidate == sample(HOME, SAMPLE_TLS)


def _deadline(_signum: int, _frame: FrameType | None) -> None:
    """Abort a hung probe with a plain error the top-level maps."""
    msg = "metadata probe deadline"
    raise TimeoutError(msg)


def main(argv: Sequence[str]) -> int:
    """Run the probe for one reviewed argument set and exit on the verdict."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--native-https",
        action="store_true",
        help="Test the existing Authentik ClusterIP with normal TLS; no proxy or custom CA",
    )
    args = parser.parse_args(argv)
    signal.signal(signal.SIGALRM, _deadline)
    signal.alarm(22)
    try:
        matched = native_service() if args.native_https else check()
    except ssl.SSLCertVerificationError as exc:
        print("certificate-rejected:", exc.verify_code)
        return 1
    except (
        OSError,
        ValueError,
        AttributeError,
        TimeoutError,
        http.client.HTTPException,
    ) as exc:
        print("metadata-unconfirmed:", type(exc).__name__)
        return 1
    finally:
        signal.alarm(0)
    print("discovery-and-jwks-match" if matched else "metadata-mismatch")
    return int(not matched)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
