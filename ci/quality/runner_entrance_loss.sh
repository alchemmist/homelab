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
d=$(mktemp -d); chain=ENTRANCE_LOSS; attached=false
cleanup() {
  # Disposable hosted runner: best-effort teardown that must always run to
  # the end, tolerating both a trap before the chain exists and a stale
  # chain left by an aborted earlier run.
  sudo systemctl stop unbound || true
  sudo rm -f /etc/unbound/unbound.conf.d/entrance-loss.conf
  if ${attached}; then sudo iptables -D OUTPUT -j "${chain}" || true; fi
  sudo iptables -F "${chain}" 2>/dev/null || true
  sudo iptables -X "${chain}" 2>/dev/null || true
  rm -rf "${d}"
}
trap cleanup EXIT
# Create idempotently: reap a stale chain left by an aborted earlier run
# instead of aborting before any test runs. Detach every stale matching
# OUTPUT jump (an aborted round may have inserted more than one), then
# flush and delete; the recreating -N stays the single honest failure.
sudo iptables -N "${chain}" 2>/dev/null \
  || {
    while sudo iptables -D OUTPUT -j "${chain}" 2>/dev/null; do :; done
    sudo iptables -F "${chain}" 2>/dev/null || true
    sudo iptables -X "${chain}" 2>/dev/null || true
    sudo iptables -N "${chain}"
  }
for addr in "${lost[@]}"; do
  for proto in tcp udp; do
    sudo iptables -A "${chain}" -d "${addr}/32" -p "${proto}" -m multiport --dports 53,80,443 -j REJECT
  done
done
# Use normal public delegation, not a local zone or a stub pointing at the survivor.
cat >"${d}/unbound.conf" <<EOF
server:
  interface: 127.0.0.1@15353
  do-ip6: no
  serve-expired: no
  prefetch: no
EOF
# Use the packaged unit, privilege drop, DNSSEC anchor and AppArmor paths.
sudo install -m 0644 "${d}/unbound.conf" /etc/unbound/unbound.conf.d/entrance-loss.conf
sudo unbound-checkconf
sudo systemctl restart unbound
for _ in {1..15}; do dig @127.0.0.1 -p 15353 +time=1 +tries=1 monori.alchemmist.xyz A +short | grep -Eq '^[0-9.]+$' && break;sleep 1;done
before=$(dig @127.0.0.1 -p 15353 +tries=1 +time=4 monori.alchemmist.xyz A +short || true)
case ${before} in 109.173.40.247|109.120.141.60|91.189.82.238) ;; *) sudo journalctl -u unbound -n 25 --no-pager; exit 1;; esac
sudo iptables -I OUTPUT 1 -j "${chain}"; attached=true
for addr in "${lost[@]}"; do
  if dig @"${addr}" +time=1 +tries=1 monori.alchemmist.xyz A +short >/dev/null 2>&1; then exit 1; fi
  if timeout 2 bash -c "exec 3<>/dev/tcp/${addr}/443" 2>/dev/null; then exit 1; fi
done
# Keep the resolver and its pre-fault cache alive across the actual TTL.
for _ in {1..48}; do
  after=$(dig @127.0.0.1 -p 15353 +time=2 +tries=1 monori.alchemmist.xyz A +short || true)
  [[ ${after} != "${survivor}" ]] || break
  sleep 2
done
[[ ${after} == "${survivor}" ]]
# Record only TCP header summaries for the one marked, anonymous apex GET.
if [[ ${1} != home ]]; then
  route=$(ip -4 route get "${survivor}")
  iface=$(awk '{for(i=1;i<NF;i++) if($i=="dev") print $(i+1)}' <<<"${route}")
  filter='host 91.189.82.238 and tcp port 443 and tcp port 48961'
  if [[ ${1} == nl ]]; then filter='host 109.120.141.60 and tcp port 443'; fi
  {
    sudo -n timeout 90 tcpdump -l -nn -S -tt -s 96 -i "${iface}" "${filter}"
  } >"${d}/apex-tcp" 2>&1 &
  cap=$!
  for _ in {1..30}; do grep -q 'listening on' "${d}/apex-tcp" && break; sleep .1; done
  grep -q 'listening on' "${d}/apex-tcp"
  rc=0
  SITE=${1} /usr/bin/python3 -m ci.quality.runner_survivor_wire || rc=$?
  sudo -n pkill -INT -P "${cap}" -x tcpdump || true
  wait "${cap}" || true
  cat "${d}/apex-tcp"
  exit "${rc}"
fi
SITE=${1} /usr/bin/python3 -m ci.quality.runner_survivor_wire
