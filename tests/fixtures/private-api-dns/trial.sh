#!/bin/sh
set -eu
name=api.socrat.alchemmist.xyz
start() {
  dnsmasq -k --user=root --port="$1" --listen-address=127.0.0.1 --bind-interfaces --no-hosts --no-resolv --conf-file="$2" --pid-file="/tmp/pid-$1" &
  pid=$!
  for _ in 1 2 3 4 5; do
    if dig +tries=1 +time=1 @127.0.0.1 -p "$1" "${name}" A >/dev/null; then return; fi
    sleep .2
  done
  exit 1
}
answer() { dig +tries=1 +time=1 +short @127.0.0.1 -p "$1" "${name}" A || return "$?"; }
expect_answer() {
  actual=$(answer "$1")
  [ "${actual}" = "$2" ]
}
wait_answer() {
  poll_count=0
  while :; do
    if actual=$(dig +tries=1 +time=1 +short @127.0.0.1 -p "$1" "${name}" A); then
      if [ "${actual}" = "$2" ]; then return; fi
    fi
    if [ "${poll_count}" -ge "$3" ]; then return 1; fi
    sleep "$4"
    poll_count=$((poll_count+1))
  done
}

switch_to() { kill "${authority}"; wait "${authority}" || :; start 15353 "/records/$1.conf"; authority=${pid}; }
start 15353 /records/home.conf; authority=${pid}
printf 'server=127.0.0.1#15353\n' >/tmp/cache.conf
start 15354 /tmp/cache.conf
expect_answer 15354 10.250.0.1
dig +noall +answer @127.0.0.1 -p 15353 "${name}" A | awk '$2==15 && $5=="10.250.0.1" {ok=1} END{exit !ok}'
switch_to moscow
expect_answer 15353 10.250.0.40; expect_answer 15354 10.250.0.1
wait_answer 15354 10.250.0.40 20 1
printf 'Home cached after switch; Moscow observed after %s polling intervals\n' "${poll_count}"
switch_to nl; expect_answer 15353 10.250.0.2
dig +tcp +short @127.0.0.1 -p 15353 "${name}" A | grep -Fx 10.250.0.2
ipv6_answers=$(dig +short @127.0.0.1 -p 15353 "${name}" AAAA)
[ -z "${ipv6_answers}" ]
dig +comments @127.0.0.1 -p 15353 "missing.${name}" A | grep -q 'status: NXDOMAIN'
switch_to home; expect_answer 15353 10.250.0.1; echo 'NL and Home answers verified; missing child NXDOMAIN'

publish_trial() {
  publish_status=0
  python3 - "$1" <<'PY' || publish_status=$?
import os, sys, time
from pathlib import Path
from tools.private_api_dns.shadow import NAME, SITES, select

case = sys.argv[1]
now = int(time.time())
report = {'at': now, 'ready': {site: site == ('moscow' if case == 'no-quorum' else case) for site in SITES}}
reports = {'home': report, 'nl': report} if case in SITES else {'home': report}
site = select(reports, now)
if site is None:
    sys.exit(2)
p = Path('/tmp/reload.hosts.new')
p.write_text(f'{SITES[site]} {NAME}\n')
os.replace(p, '/tmp/reload.hosts')
PY
  [ "${publish_status}" = "${2:-0}" ]
  if [ "${publish_status}" -ne 0 ]; then return; fi
  kill -HUP "${reload_pid}"
}

printf '10.250.0.1 %s\n' "${name}" >/tmp/reload.hosts
printf 'local=/%s/\nlocal-ttl=15\naddn-hosts=/tmp/reload.hosts\n' "${name}" >/tmp/reload.conf
start 15355 /tmp/reload.conf; reload_pid=${pid}
expect_answer 15355 10.250.0.1
(
  for _ in $(seq 1 60); do
    case $(answer 15355) in 10.250.0.1|10.250.0.40|10.250.0.2) : ;; *) exit 1 ;; esac
    sleep .05
  done
) & sampler=$!
for pair in 'moscow 10.250.0.40' 'nl 10.250.0.2' 'home 10.250.0.1'; do
  set -- "${pair%% *}" "${pair#* }"
  publish_trial "$1"
  wait_answer 15355 "$2" 10 .1
  inode=$(ls -i /tmp/reload.hosts); sum=$(cksum /tmp/reload.hosts)
  publish_trial no-quorum 2
  after_inode=$(ls -i /tmp/reload.hosts)
  after_sum=$(cksum /tmp/reload.hosts)
  [ "${after_inode}" = "${inode}" ]; [ "${after_sum}" = "${sum}" ]
  expect_answer 15355 "$2"; kill -0 "${reload_pid}"
done
wait "${sampler}"
printf 'Same resolver PID; 60 valid sampled answers; no-quorum retained each last record\n'

cat >/tmp/default-upstream.conf <<DEFAULT
host-record=${name},192.0.2.99
host-record=wiki.socrat.alchemmist.xyz,192.0.2.10
host-record=child.${name},192.0.2.11
DEFAULT
start 15356 /tmp/default-upstream.conf
cat >/tmp/native-forwarder.conf <<FORWARD
cache-size=0
server=127.0.0.1#15356
server=/${name}/127.0.0.1#15355
server=/*.${name}/#
FORWARD
start 53 /tmp/native-forwarder.conf
printf 'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n' >/etc/resolv.conf
native_check() {
  python3 - "$1" "$2" <<'PY'
import socket, sys
name, expected = sys.argv[1:]
try:
    answers = {r[4][0] for r in socket.getaddrinfo(name, 16443, socket.AF_INET, socket.SOCK_STREAM)}
except socket.gaierror:
    answers = set()
assert answers == ({expected} if expected else set()), (name, answers)
PY
}
native_check "${name}" 10.250.0.1
native_check "child.${name}" 192.0.2.11
native_check wiki.socrat.alchemmist.xyz 192.0.2.10
kill "${reload_pid}"; wait "${reload_pid}" || :
native_check "${name}" ''
native_check wiki.socrat.alchemmist.xyz 192.0.2.10
printf 'Native lookup: exact API private; sibling and child unchanged; no public fallback on loss\n'

cat /records/home.conf >/tmp/stage.conf
printf 'txt-record=%s,71\n' "${name}" >>/tmp/stage.conf
start 15358 /tmp/stage.conf
snapshot() {
  python3 - "$1" "$2" <<'PY'
import json, sys, time
from pathlib import Path
report = {'at': int(time.time()) - int(sys.argv[2]), 'ready': {'home': True, 'moscow': False, 'nl': False}}
Path('/tmp/trial.json').write_text(json.dumps({'generation': int(sys.argv[1]), 'reports': {'nl': report, 'home': report}}))
PY
}
set -- python3 -m tools.private_api_dns.leased_source /tmp/trial.json --stage 15358 --port 15359 --engine dnsmasq
snapshot 72 0
if "$@" >/dev/null 2>&1; then exit 1; fi
snapshot 71 55
"$@" >/tmp/lease.log 2>&1 & source_pid=$!
sleep 1; expect_answer 15359 10.250.0.1; wait "${source_pid}" || :
if dig +tries=1 +time=1 @127.0.0.1 -p 15359 "${name}" A >/dev/null; then exit 1; fi
sleep 2
if "$@" >/dev/null 2>&1; then exit 1; fi
snapshot 71 55
"$@" >/tmp/readmit.log 2>&1 & source_pid=$!
sleep 1; expect_answer 15359 10.250.0.1; wait "${source_pid}" || :
printf 'Expired source withdrawn on wire; stale replay denied; fresh quorum readmitted\n'
