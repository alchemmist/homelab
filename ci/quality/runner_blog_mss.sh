#!/usr/bin/env bash
# Disposable hosted client only. Never change host MTU, DNS, a server or a VPN listener.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
chain=BLOG_CLIENT_SYN
cleanup(){ sudo iptables -t mangle -D OUTPUT -j "${chain}" 2>/dev/null || true; sudo iptables -t mangle -F "${chain}" 2>/dev/null || true; sudo iptables -t mangle -X "${chain}" 2>/dev/null || true; }
trap cleanup EXIT
# Create idempotently: reap a stale chain left by an aborted earlier run
# instead of aborting before any test runs. Detach every stale matching
# OUTPUT jump (an aborted round may have inserted more than one), then
# flush and delete; the recreating -N stays the single honest failure.
sudo iptables -t mangle -N "${chain}" 2>/dev/null \
  || {
    while sudo iptables -t mangle -D OUTPUT -j "${chain}" 2>/dev/null; do :; done
    sudo iptables -t mangle -F "${chain}" 2>/dev/null || true
    sudo iptables -t mangle -X "${chain}" 2>/dev/null || true
    sudo iptables -t mangle -N "${chain}"
  }
sudo iptables -t mangle -I OUTPUT 1 -j "${chain}"
for round in 1 2 3; do
  for setting in default narrowed; do
    sudo iptables -t mangle -F "${chain}"
    if [[ ${setting} == narrowed ]]; then
      sudo iptables -t mangle -A "${chain}" -d 91.189.82.238/32 -p tcp --dport 443 --tcp-flags SYN,RST SYN -m tcpmss --mss 1101:65535 -j TCPMSS --set-mss 1100
    fi
    ROUND=${round} SETTING=${setting} python3 - <<'PY'
import json, os
from concurrent.futures import ThreadPoolExecutor
from ci.quality.public_blog_transfer import sample
with ThreadPoolExecutor(3) as pool:
    rows=list(pool.map(lambda ip: sample(ip,'h2','alchemmist.xyz'),('109.173.40.247','109.120.141.60','91.189.82.238')))
print(json.dumps({'round':os.environ['ROUND'],'clientMSS':os.environ['SETTING'],'h2Identity':rows}))
# A diagnosis, not entrance acceptance. Surface protocol downgrade and invalid measurements.
if any(r.get('version')!='2' or r.get('encoding')!='identity' for r in rows): raise SystemExit(1)
PY
    if [[ ${setting} == narrowed ]]; then
      sudo iptables -t mangle -L "${chain}" -nvx | awk '$3=="TCPMSS" {seen+=$1} END{print "matched client SYNs:",seen;exit !(seen>0)}'
    fi
  done
done
