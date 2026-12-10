#!/usr/bin/env bash
set -euo pipefail
umask 077
mode=${1:-backends}
case "$mode" in
  backends) port=6443; addresses=(10.250.0.1 10.250.0.3 10.250.0.41) ;;
  candidates) port=16443; addresses=(10.250.0.1 10.250.0.40 10.250.0.2) ;;
  *) printf 'Usage: %s [backends|candidates]\n' "$0" >&2; exit 2 ;;
esac
host=api.socrat.alchemmist.xyz
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
kubectl --context Socrat --request-timeout=5s -n default get configmap kube-root-ca.crt \
  -o 'jsonpath={.data.ca\.crt}' >"$work/ca"
openssl x509 -in "$work/ca" -noout -checkend 0 >/dev/null
failed=0
for address in "${addresses[@]}"; do
  if code=$(curl -qsS --noproxy '*' --cacert "$work/ca" --proto '=https' \
      --resolve "$host:$port:$address" --connect-timeout 2 --max-time 5 \
      --max-filesize 65536 -o "$work/body" -w '%{http_code}' "https://$host:$port/cacerts") \
      && [[ $code == 200 ]] && cmp -s "$work/ca" "$work/body"; then
    printf '%s:%s hostname TLS and /cacerts bytes match\n' "$address" "$port"
  else
    printf '%s:%s FAILED (HTTP %s)\n' "$address" "$port" "${code:-unknown}" >&2
    failed=1
  fi
done
exit "$failed"
