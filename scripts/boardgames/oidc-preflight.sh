#!/usr/bin/env bash
set -uo pipefail

origin=https://boardgames-dev.socrat.alchemmist.xyz
base=https://auth.socrat.alchemmist.xyz/application/o
issuer=${base}/boardgames-dev/

fetch() {
  local result
  result=$(curl -q --silent --fail --proto '=https' --connect-timeout 4 --max-time 10 \
    --max-filesize 1048576 --write-out '%{http_code}' "$1") || return 1
  [[ ${result: -3} == 200 ]] || return 1
  printf '%s' "${result%???}"
}

case "${1:-}" in
  origin)
    if ! fetch "${origin}/" | grep -F 'library.js' >/dev/null; then
      echo 'Private origin: check DNS, TLS and the staged library root.' >&2
      exit 1
    fi
    echo 'Private library root reachable; browser sign-in not tested.'
    ;;
  issuer)
    if ! fetch "${issuer}.well-known/openid-configuration" | jq -es \
      --arg issuer "${issuer}" --arg base "${base}" '
        length == 1 and (.[0] |
          .issuer == $issuer and
          .authorization_endpoint == ($base + "/authorize/") and
          .token_endpoint == ($base + "/token/") and
          .jwks_uri == ($issuer + "jwks/") and
          (.id_token_signing_alg_values_supported | arrays | index("RS256") != null) and
          (.code_challenge_methods_supported | arrays | index("S256") != null) and
          (.token_endpoint_auth_methods_supported | arrays | index("client_secret_basic") != null))
      ' >/dev/null 2>&1; then
      echo 'Issuer: discovery unavailable or incompatible with the pilot.' >&2
      exit 1
    fi
    if ! fetch "${issuer}jwks/" | jq -es '
        length == 1 and (.[0].keys | arrays | any(
          .kty == "RSA" and (.use // "sig") == "sig" and (.alg // "RS256") == "RS256" and
          ([.kid, .n, .e] | all(type == "string" and length > 0))))
      ' >/dev/null 2>&1; then
      echo 'Issuer: no compatible public signing key.' >&2
      exit 1
    fi
    echo 'Discovery and public keys match; no token exchange attempted.'
    ;;
  *) echo 'Usage: oidc-preflight.sh origin|issuer' >&2; exit 2 ;;
esac
