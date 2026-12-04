#!/usr/bin/env bash
# Read-only endpoint-side TCP_INFO. Run on socrat-2 by SSH, no sudo or capture.
# Arguments: announced external client IPv4 and UTC start (epoch seconds).
set -euo pipefail
[[ $(hostname -s) == socrat-2 && $# == 2 ]]
ip=$1; start=$2
python3 - "$ip" "$start" <<'PY'
import ipaddress,sys,time
ip=ipaddress.IPv4Address(sys.argv[1]); delta=int(sys.argv[2])-time.time()
if not ip.is_global or not sys.argv[2].isascii() or not sys.argv[2].isdigit() or not -1<=delta<=90:
    raise SystemExit('invalid external observer or stale window')
PY
[[ $(ss -Hlnt '( sport = :19444 )') == *10.250.0.2:19444* ]]
while (( $(date +%s) < start-1 )); do sleep .2; done
while (( $(date +%s) < start+42 )); do
  rows=$(ss -Htnio "( sport = :19444 and dst $ip )")
  if [[ -n $rows ]]; then date -u +%s.%N; printf '%s\n' "$rows"; fi
  sleep .12
done
