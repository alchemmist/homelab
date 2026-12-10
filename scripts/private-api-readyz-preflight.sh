#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  home|moscow|nl) region=$1 ;;
  *) printf 'Usage: %s home|moscow|nl\n' "$0" >&2; exit 2 ;;
esac

if (( $# != 1 && $# != 3 )); then
  printf 'Usage: %s REGION [ANCHOR_NAMESPACE ANCHOR_NAME]\n' "$0" >&2
  exit 2
fi
namespace=${2-default}
anchor=${3-private-api-publication-trial-authz}
label='[a-z0-9]([-a-z0-9]*[a-z0-9])?'
if [[ ! ${namespace} =~ ^${label}$ || ! ${anchor} =~ ^${label}(\.${label})*$ || ${#namespace} -gt 63 || ${#anchor} -gt 253 ]]; then
  printf 'Invalid anchor namespace or name\n' >&2
  exit 2
fi

client=(kubectl --context Socrat --server=https://10.250.0.1:6443 --tls-server-name=api.socrat.alchemmist.xyz --request-timeout=5s "--as=socrat-api-readyz-${region}" --as-group=system:authenticated)
expect_denied() {
  local answer rc=0
  answer=$("${client[@]}" auth can-i "$@") || rc=$?
  if [[ ${rc} != 1 || ${answer} != no ]]; then
    printf 'Expected explicit denial: %s\n' "$*" >&2
    return 1
  fi
}

expect_denied list nodes
expect_denied list pods --all-namespaces
expect_denied get secrets --all-namespaces
# The disposable anchor uses a generated name in default. Check both collection
# create and named operations; never create an anchor to test authorization.
expect_denied create configmaps "--namespace=${namespace}"
for verb in get patch update delete; do
  expect_denied "${verb}" "configmap/${anchor}" "--namespace=${namespace}"
done
expect_denied create certificatesigningrequests.certificates.k8s.io
expect_denied update certificatesigningrequests.certificates.k8s.io --subresource=approval
expect_denied patch certificatesigningrequests.certificates.k8s.io --subresource=approval
expect_denied approve signers.certificates.k8s.io/kubernetes.io/kube-apiserver-client
for address in 10.250.0.1 10.250.0.3 10.250.0.41; do
  result=$("${client[@]}" --server="https://${address}:6443" get --raw=/readyz)
  [[ ${result} == ok ]] || { printf 'Readiness failed: %s\n' "${address}" >&2; exit 1; }
  printf '%s: impersonated GET /readyz succeeded at %s\n' "${region}" "${address}"
done
