"""Offline Monori discovery contract; metadata must come from a trusted collector.

This validates supplied evidence only, not its provenance or current reachability.
No endpoint is fetched, followed, or used to initiate login.
"""

HOST = "https://auth.socrat.alchemmist.xyz"
ISSUER = HOST + "/application/o/monori/"
DISCOVERY_URL = ISSUER + ".well-known/openid-configuration"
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
        and metadata["status"] == 200
        and metadata.get("tls_verified") is True
        and metadata.get("redirects_followed") is False
        and isinstance(metadata.get("content_type"), str)
        and metadata["content_type"].split(";", 1)[0].strip().lower()
        == "application/json"
        and all(document.get(key) == value for key, value in ENDPOINTS.items())
    )
