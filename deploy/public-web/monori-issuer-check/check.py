"""Compare only Monori's public discovery and JWKS before selecting a TLS frontend."""

import argparse
import http.client
import json
import signal
import socket
import ssl
import sys

HOST = "auth.socrat.alchemmist.xyz"
ISSUER = "https://" + HOST + "/application/o/monori/"
BASE = "/application/o/monori/"
LIMIT = 131072
HOME = "10.43.218.222"
BACK = "10.43.154.155"


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def fetch(ip, path, tls):
    if path not in (BASE + ".well-known/openid-configuration", BASE + "jwks/"):
        raise ValueError("unapproved path")
    with socket.create_connection((ip, 443 if tls else 80), timeout=3) as raw:
        with (
            ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
            if tls
            else raw as conn
        ):
            scheme = "" if tls else "X-Forwarded-Proto: https\r\n"
            request = f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\n{scheme}Accept: application/json\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n"
            conn.sendall(request.encode("ascii"))
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                if (
                    response.status != 200
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError(f"not-json-200:{response.status}")
                body = response.read(LIMIT + 1)
                if len(body) > LIMIT or response.length not in (None, 0):
                    raise ValueError("incomplete-or-oversized")
                return json.loads(body, object_pairs_hook=unique)


def checked_endpoints(config):
    # The pinned backend follows these metadata URLs. A matching issuer alone
    # does not bind the destination of its client-authenticated token exchange.
    expected = {
        "issuer": ISSUER,
        "authorization_endpoint": "https://" + HOST + "/application/o/authorize/",
        "token_endpoint": "https://" + HOST + "/application/o/token/",
        "jwks_uri": ISSUER + "jwks/",
    }
    if not isinstance(config, dict) or any(
        config.get(k) != v for k, v in expected.items()
    ):
        raise ValueError("unexpected-oidc-endpoints")


def sample(ip, tls):
    config = fetch(ip, BASE + ".well-known/openid-configuration", tls)
    checked_endpoints(config)
    jwks = fetch(ip, BASE + "jwks/", tls)
    if not isinstance(jwks.get("keys"), list) or not jwks["keys"]:
        raise ValueError("empty-key-set")
    return config, jwks


def native_service(fetch_sample=sample):
    """Use exactly the trust a direct hostAliases switch would rely on."""
    before = fetch_sample(HOME, True)
    try:
        direct = fetch_sample(BACK, True)
    finally:
        # An independently valid HOME after-control is required even on rejection.
        after = fetch_sample(HOME, True)
    return before == direct == after


def check():
    reference = sample(HOME, True)
    print("trusted-home-before", flush=True)
    candidate = sample(BACK, False)
    print("native-http-metadata-sampled", flush=True)
    return reference == candidate == sample(HOME, True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--native-https",
        action="store_true",
        help="Test the existing Authentik ClusterIP with normal TLS; no proxy or custom CA",
    )
    args = parser.parse_args()
    signal.alarm(22)
    try:
        matched = native_service() if args.native_https else check()
    except ssl.SSLCertVerificationError as exc:
        print("certificate-rejected:", exc.verify_code)
        sys.exit(1)
    except (OSError, ValueError, AttributeError, http.client.HTTPException) as exc:
        print("metadata-unconfirmed:", type(exc).__name__)
        sys.exit(1)
    print("discovery-and-jwks-match" if matched else "metadata-mismatch")
    sys.exit(int(not matched))
