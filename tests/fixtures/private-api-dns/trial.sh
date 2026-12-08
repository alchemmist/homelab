#!/bin/sh
set -eu
name=api.socrat.alchemmist.xyz
start() {
  dnsmasq -k --user=root --port="$1" --listen-address=127.0.0.1 --bind-interfaces --no-hosts --no-resolv --conf-file="$2" --pid-file="/tmp/pid-$1" &
  pid=$!
  for i in 1 2 3 4 5; do
    if dig +tries=1 +time=1 @127.0.0.1 -p "$1" "$name" A >/dev/null; then return; fi
    sleep .2
  done
  exit 1
}
answer() { dig +tries=1 +time=1 +short @127.0.0.1 -p "$1" "$name" A; }
switch_to() { kill "$authority"; wait "$authority" || :; start 15353 "/records/$1.conf"; authority=$pid; }
start 15353 /records/home.conf; authority=$pid
printf 'server=127.0.0.1#15353\n' >/tmp/cache.conf
start 15354 /tmp/cache.conf
[ "$(answer 15354)" = 10.250.0.1 ]
dig +noall +answer @127.0.0.1 -p 15353 "$name" A | awk '$2==15 && $5=="10.250.0.1" {ok=1} END{exit !ok}'
switch_to moscow
[ "$(answer 15353)" = 10.250.0.40 ]; [ "$(answer 15354)" = 10.250.0.1 ]
i=0
until [ "$(answer 15354)" = 10.250.0.40 ]; do i=$((i+1)); [ "$i" -le 20 ]; sleep 1; done
printf 'Home cached after switch; Moscow observed after %s polling intervals\n' "$i"
switch_to nl; [ "$(answer 15353)" = 10.250.0.2 ]
dig +tcp +short @127.0.0.1 -p 15353 "$name" A | grep -Fx 10.250.0.2
[ -z "$(dig +short @127.0.0.1 -p 15353 "$name" AAAA)" ]
dig +comments @127.0.0.1 -p 15353 "missing.$name" A | grep -q 'status: NXDOMAIN'
switch_to home; [ "$(answer 15353)" = 10.250.0.1 ]; echo 'NL and Home answers verified; missing child NXDOMAIN'
