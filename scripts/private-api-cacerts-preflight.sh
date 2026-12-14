#!/usr/bin/env bash
set -euo pipefail
umask 077
mode=${1:-backends}
source_host=${2:-operator}
if [[ $# -gt 2 || ( "${source_host}" != operator && "${source_host}" != socrat-[0-5] ) ]]; then
  echo 'Expected optional source: operator or socrat-0 through socrat-5' >&2; exit 2
fi
case "${mode}" in backends|candidates) ;; *) echo 'Expected backends or candidates' >&2; exit 2 ;; esac
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
kubectl --context Socrat --request-timeout=5s -n default get configmap kube-root-ca.crt \
  -o 'jsonpath={.data.ca\.crt}' >"${work}/ca"
openssl x509 -in "${work}/ca" -noout -checkend 0 >/dev/null
if [[ "${source_host}" != operator ]]; then
  ssh_options=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ConnectTimeout=5)
  if [[ "${source_host}" == socrat-2 ]]; then
    ssh_options+=(-o Hostname=10.250.0.2 -o Port=2222 -o 'HostKeyAlias=[socrat.alchemmist.xyz]:2224')
  fi
  remote_script=$(cat <<'REMOTE'
set -euo pipefail
[[ $(hostname) == "$1" ]] || exit 2
shift
umask 077
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cat >"$work/ca"
REMOTE
  )
  remote_script+=$'\n'"$(cat "$(dirname "$0")/private-api-cacerts-wire.sh")"
  printf -v remote_command 'timeout 40 bash -c %q -- %q %q' "${remote_script}" "${source_host}" "${mode}"
  ssh_args=("${ssh_options[@]}" "${source_host}" "${remote_command}")
  ssh "${ssh_args[@]}" <"${work}/ca"
else
  bash "$(dirname "$0")/private-api-cacerts-wire.sh" "${mode}" "${work}"
fi
