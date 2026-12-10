#!/usr/bin/env bash
set -euo pipefail
umask 077
mode=${1:-backends}
source_host=${2:-operator}
if [[ $# -gt 2 || ( "${source_host}" != operator && "${source_host}" != socrat-3 ) ]]; then
  echo 'Expected optional source: operator or socrat-3' >&2; exit 2
fi
case "${mode}" in backends|candidates) ;; *) echo 'Expected backends or candidates' >&2; exit 2 ;; esac
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
kubectl --context Socrat --request-timeout=5s -n default get configmap kube-root-ca.crt \
  -o 'jsonpath={.data.ca\.crt}' >"${work}/ca"
openssl x509 -in "${work}/ca" -noout -checkend 0 >/dev/null
if [[ "${source_host}" == socrat-3 ]]; then
  remote_script=$(cat <<'REMOTE'
set -euo pipefail
umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cat >"$work/ca"
REMOTE
  )
  remote_script+=$'\n'"$(cat "$(dirname "$0")/private-api-cacerts-wire.sh")"
  printf -v remote_command 'timeout 40 bash -c %q -- %q' "${remote_script}" "${mode}"
  ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ConnectTimeout=5 \
    socrat-3 "${remote_command}" <"${work}/ca"
else
  bash "$(dirname "$0")/private-api-cacerts-wire.sh" "${mode}" "${work}"
fi
