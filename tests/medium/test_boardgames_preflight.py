"""Exercise the two read-only pilot checks without network or credentials."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/boardgames/oidc-preflight.sh"
BASE = "https://auth.socrat.alchemmist.xyz/application/o/"
ISSUER = BASE + "boardgames-dev/"
DISCOVERY = {
    "issuer": ISSUER,
    "authorization_endpoint": BASE + "authorize/",
    "token_endpoint": BASE + "token/",
    "jwks_uri": ISSUER + "jwks/",
    "id_token_signing_alg_values_supported": ["RS256"],
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
}
KEYS = {"keys": [{"kty": "RSA", "kid": "fixture", "n": "fixture", "e": "AQAB"}]}


@pytest.mark.parametrize(
    ("mode", "code", "metadata", "keys", "success"),
    [
        ("origin", 200, DISCOVERY, KEYS, True),
        ("origin", 302, DISCOVERY, KEYS, False),
        ("issuer", 200, DISCOVERY, KEYS, True),
        ("issuer", 404, DISCOVERY, KEYS, False),
        ("issuer", 200, {**DISCOVERY, "issuer": BASE}, KEYS, False),
        ("issuer", 200, {**DISCOVERY, "jwks_uri": BASE}, KEYS, False),
        ("issuer", 200, {**DISCOVERY, "code_challenge_methods_supported": []}, KEYS, False),
        ("issuer", 200, DISCOVERY, {"keys": []}, False),
    ],
)
def test_private_pilot_preflight(
    tmp_path: Path, mode: str, code: int, metadata: object, keys: object, *, success: bool
) -> None:
    """Reject redirects, missing discovery, untrusted endpoints and missing keys."""
    curl = tmp_path / "curl"
    curl.write_text("""#!/usr/bin/env bash
set -eu
issuer=https://auth.socrat.alchemmist.xyz/application/o/boardgames-dev/
case "${!#}" in
  https://boardgames-dev.socrat.alchemmist.xyz/) printf 'fixture library.js' ;;
  "${issuer}.well-known/openid-configuration") printf '%s' "$METADATA" ;;
  "${issuer}jwks/") printf '%s' "$KEYS" ;;
  *) exit 1 ;;
esac
printf '%s' "$CODE"
""")
    curl.chmod(0o700)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CODE": str(code),
        "KEYS": json.dumps(keys),
        "METADATA": json.dumps(metadata),
    }
    result = subprocess.run(["bash", str(SCRIPT), mode], env=env, capture_output=True, check=False)
    assert result.returncode == (0 if success else 1)
    assert b"fixture" not in result.stdout + result.stderr
