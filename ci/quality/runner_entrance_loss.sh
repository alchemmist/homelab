#!/usr/bin/env bash
# Disposable hosted runner only: isolate this client, never touch public infrastructure.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
case ${1:-} in
  home) survivor=109.173.40.247; lost=(109.120.141.60 91.189.82.238);;
  nl) survivor=109.120.141.60; lost=(109.173.40.247 91.189.82.238);;
  moscow) survivor=91.189.82.238; lost=(109.173.40.247 109.120.141.60);;
  *) exit 2;;
esac
d=$(mktemp -d); chain=ENTRANCE_LOSS; resolver=''
cleanup() {
  [[ -z $resolver ]] || kill "$resolver" 2>/dev/null || true
  sudo iptables -D OUTPUT -j "$chain" || true
  sudo iptables -F "$chain"; sudo iptables -X "$chain"; rm -rf "$d"
}
sudo iptables -N "$chain"; trap cleanup EXIT
for addr in "${lost[@]}"; do
  for proto in tcp udp; do
    sudo iptables -A "$chain" -d "$addr/32" -p "$proto" -m multiport --dports 53,80,443 -j REJECT
  done
done
# Use normal public delegation, not a local zone or a stub pointing at the survivor.
cat >"$d/unbound.conf" <<EOF
server:
  interface: 127.0.0.1@15353
  username: ""
  chroot: ""
  directory: "$d"
  pidfile: ""
  do-ip6: no
  module-config: "validator iterator"
  trust-anchor-file: /usr/share/dns/root.key
  serve-expired: no
  prefetch: no
EOF
unbound -d -c "$d/unbound.conf" >"$d/resolver.log" 2>&1 & resolver=$!
for _ in {1..15}; do dig @127.0.0.1 -p 15353 +time=1 +tries=1 monori.alchemmist.xyz A +short | grep -Eq '^[0-9.]+$' && break;sleep 1;done
before=$(dig @127.0.0.1 -p 15353 +tries=1 +time=4 monori.alchemmist.xyz A +short)
case $before in 109.173.40.247|109.120.141.60|91.189.82.238) ;; *) cat "$d/resolver.log"; exit 1;; esac
sudo iptables -I OUTPUT 1 -j "$chain"
for addr in "${lost[@]}"; do
  if dig @"$addr" +time=1 +tries=1 monori.alchemmist.xyz A +short >/dev/null 2>&1; then exit 1; fi
  if timeout 2 bash -c "exec 3<>/dev/tcp/$addr/443" 2>/dev/null; then exit 1; fi
done
# Keep the resolver and its pre-fault cache alive across the actual TTL.
for _ in {1..48}; do
  after=$(dig @127.0.0.1 -p 15353 +time=2 +tries=1 monori.alchemmist.xyz A +short || true)
  [[ $after != "$survivor" ]] || break
  sleep 2
done
[[ $after == "$survivor" ]]
SITE=$1 /usr/bin/python3 -m ci.quality.runner_survivor_wire
