#!/usr/bin/env bash
# Read-only endpoint-side TCP_INFO. Run on socrat-2 by SSH, no sudo or capture.
# Arguments: announced external client IPv4 and UTC start (epoch seconds).
set -euo pipefail
host=$(hostname -s)
if [[ ${host} != socrat-2 || $# -ne 2 ]]; then
  exit 2
fi
ip=${1}
start=${2}
python3 - "${ip}" "${start}" <<'PY'
import ipaddress,sys,time
ip=ipaddress.IPv4Address(sys.argv[1]); delta=int(sys.argv[2])-time.time()
if not ip.is_global or not sys.argv[2].isascii() or not sys.argv[2].isdigit() or not -1<=delta<=90:
    raise SystemExit('invalid external observer or stale window')
PY
listener=$(ss -Hlnt '( sport = :19445 )')
if [[ ${listener} != *10.250.0.2:19445* ]]; then
  exit 1
fi
while true; do
  now=$(date +%s)
  if [[ ${now} -ge $((start - 1)) ]]; then break; fi
  sleep .2
done
while true; do
  now=$(date +%s)
  if [[ ${now} -ge $((start + 42)) ]]; then break; fi
  rows=$(ss -Htnio "( sport = :19445 and dst ${ip} )")
  if [[ -n ${rows} ]]; then
    date -u +%s.%N
    printf '%s
' "${rows}"
  fi
  sleep .12
done
