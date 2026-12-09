#!/usr/bin/env bash
set -euo pipefail
root=$(pwd)
d=$(mktemp -d)
stage_pid=''; responder=''
cleanup() { for pid in "${responder}" "${stage_pid}"; do if test -n "${pid}"; then kill "${pid}" 2>/dev/null || :; wait "${pid}" 2>/dev/null || :; fi; done; rm -rf "${d}"; }
on_exit() { if test "$1" != 0; then cat stage.log lease.log 2>/dev/null || :; fi; cleanup; }
trap 'on_exit "$?"' EXIT
cd "${d}"
export PYTHONPATH="${root}" PYTHONDONTWRITEBYTECODE=1
name=api.socrat.alchemmist.xyz
stage=25358
port=25359
cat >zone <<'ZONE'
$TTL 0
@ IN SOA localhost. hostmaster.localhost. 1 60 60 3600 0
@ IN NS localhost.
@ IN A 10.250.0.40
@ IN TXT "83"
ZONE
cat >Corefile <<CFG
${name}:${stage} {
 bind 127.0.0.1
 file ${d}/zone
}
CFG
coredns -conf Corefile >stage.log 2>&1 & stage_pid=$!
sleep 1
kill -0 "${stage_pid}"
snapshot() { python3 - "$1" <<'PY'
import json,sys,time
r={'at':int(time.time())-55,'ready':{'home':False,'moscow':True,'nl':True}}
open('grant.json','w').write(json.dumps({'generation':int(sys.argv[1]),'reports':{'moscow':r,'nl':r}}))
PY
}
run=(python3 -m tools.private_api_dns.leased_source grant.json --stage "${stage}" --port "${port}")
snapshot 84
if "${run[@]}" >/dev/null 2>&1; then exit 1; fi
snapshot 83
"${run[@]}" >lease.log 2>&1 & responder=$!
sleep 1
query=(dig +time=1 +tries=1 @127.0.0.1 -p "${port}")
"${query[@]}" "${name}" A +noall +answer | grep -Eq '0[[:space:]]+IN[[:space:]]+A[[:space:]]+10\.250\.0\.40$'
answer=$("${query[@]}" "${name}" A +tcp +short)
test "${answer}" = 10.250.0.40
"${query[@]}" "${name}" AAAA +comments | grep -q 'ANSWER: 0'
"${query[@]}" "child.${name}" A +comments | grep -q 'status: REFUSED'
wait "${responder}" || :; responder=''
if "${query[@]}" "${name}" A >/dev/null 2>&1; then exit 1; fi
sleep 2
if "${run[@]}" >/dev/null 2>&1; then exit 1; fi
printf 'CoreDNS grant verified: scoped A TTL 0, child refused, expired source silent, stale replay denied\n'
