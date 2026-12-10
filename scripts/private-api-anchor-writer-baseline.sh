#!/usr/bin/env bash
# Read-only pre-binding control. No service account, token or binding is created.
set -euo pipefail
ns=default
identity=private-api-anchor-writer-trial
subject="system:serviceaccount:${ns}:${identity}"
client=(kubectl --context Socrat --server=https://10.250.0.1:6443 --tls-server-name=api.socrat.alchemmist.xyz --insecure-skip-tls-verify=false --request-timeout=5s -n "${ns}")
for resource in serviceaccount role rolebinding; do
  found=$("${client[@]}" get "${resource}/${identity}" --ignore-not-found -o name)
  [[ -z ${found} ]] || { printf 'Occupied trial identity or RBAC slot: %s\n' "${resource}" >&2; exit 1; }
done
review=("${client[@]}" "--as=${subject}" --as-group=system:authenticated --as-group=system:serviceaccounts "--as-group=system:serviceaccounts:${ns}" auth can-i)
denied() {
  local answer rc=0
  answer=$("${review[@]}" "$@") || rc=$?
  [[ ${answer} == no && ${rc} == 1 ]] || { printf 'Missing explicit baseline denial: %s\n' "$*" >&2; exit 1; }
}
for verb in get patch update delete; do
  denied "${verb}" configmap/private-api-publication-trial-authz
done
for verb in create list watch deletecollection; do
  denied "${verb}" configmaps
done
denied get secrets
denied create serviceaccounts --subresource=token
printf 'Absent trial slots; all ten pre-binding authorization checks explicitly denied.\n'
