#!/usr/bin/env bash
set -euo pipefail
case ${1:-} in
  absent|present) phase=$1 ;;
  *) echo 'Usage: check-witness.sh absent|present' >&2; exit 2 ;;
esac
host=compute.socrat.alchemmist.xyz
marker=socrat-compute-rehearsal
path=/.well-known/acme-challenge/${marker}
umask 077
tmp=$(mktemp -d)
trap 'rm -rf "${tmp}"' EXIT
printf '%s.not-an-acme-account' "${marker}" >"${tmp}/expected"
failed=0
check() {
  local status
  if ! status=$(curl -q --noproxy '*' --silent --show-error --max-time 6 --max-filesize 32768 \
    --resolve "$1:80:${ip}" --request "$2" --output "${tmp}/body" --write-out '%{http_code}' "http://$1$3"); then
    failed=1
    return
  fi
  printf '%s %s %s %s %s\n' "${ip}" "$1" "$2" "$3" "${status}"
  if [[ $4 == present ]]; then
    if [[ ${status} != 200 ]] || ! cmp -s "${tmp}/expected" "${tmp}/body"; then failed=1; fi
  elif [[ ! ${status} =~ ^(301|302|307|308|403|404|405)$ ]] || grep -Fq "${marker}.not-an-acme-account" "${tmp}/body"; then
    failed=1
  fi
}
for ip in 109.173.40.247 91.189.82.238 109.120.141.60; do
  check "${host}" GET "${path}" "${phase}"
  check "${host}" GET "${path}x" absent
  check "${host}" GET "${path}/nested" absent
  check "${host}" POST "${path}" absent
  check "${host}" GET /v1/jobs absent
  check wrong.invalid GET "${path}" absent
done
exit "${failed}"
