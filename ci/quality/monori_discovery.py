"""Offline Monori discovery contract; metadata must come from a trusted collector.

This validates supplied evidence only, not its provenance or current reachability.
No endpoint is fetched, followed, or used to initiate login.
"""

import json
from collections.abc import Sequence

HOST = "https://auth.socrat.alchemmist.xyz"
ISSUER = HOST + "/application/o/monori/"
DISCOVERY_URL = ISSUER + ".well-known/openid-configuration"
HTTP_OK = 200
MAX_DISCOVERY_BYTES = 65536
ENDPOINTS = {
    "issuer": ISSUER,
    "authorization_endpoint": HOST + "/application/o/authorize/",
    "token_endpoint": HOST + "/application/o/token/",
    "jwks_uri": ISSUER + "jwks/",
}


def valid_discovery(document: object, metadata: object) -> bool:
    """Require exact endpoints and trusted, verified, nonredirected HTTP evidence.

    The caller supplies collector metadata separately from the untrusted JSON.
    A positive result is not login, token, JWKS availability, or failover proof.
    """
    if not isinstance(metadata, dict) or not isinstance(document, dict):
        return False
    return (
        metadata.get("url") == DISCOVERY_URL
        and type(metadata.get("status")) is int
        and metadata["status"] == HTTP_OK
        and metadata.get("tls_verified") is True
        and metadata.get("redirects_followed") is False
        and isinstance(metadata.get("content_type"), str)
        and metadata["content_type"].split(";", 1)[0].strip().lower() == "application/json"
        and all(document.get(key) == value for key, value in ENDPOINTS.items())
    )


def unique_object(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    """Build an object literal, refusing duplicated discovery fields."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            message = "Duplicate discovery field"
            raise ValueError(message)
        result[key] = value
    return result


def valid_discovery_response(body: object, metadata: object) -> bool:
    """Validate at most 64 KiB of raw provider JSON, without making requests.

    Reject duplicate fields before converting to dictionaries. Collector metadata
    is separate trusted input; this does not establish live readiness.
    """
    if not isinstance(body, bytes) or len(body) > MAX_DISCOVERY_BYTES:
        return False
    try:
        document = json.loads(body.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return False
    return valid_discovery(document, metadata)
