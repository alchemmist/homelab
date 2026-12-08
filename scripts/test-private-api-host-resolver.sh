#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
before=$(sha256sum /etc/resolv.conf)
unshare --user --map-root-user --mount --propagation private --net --fork bash -s -- "$work" <<'TRIAL'
set -euo pipefail
work=$1
ip link set lo up
ip link add trial0 type dummy
ip addr add 192.0.2.1/32 dev trial0
ip link set trial0 up
printf 'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n' >"$work/resolv.conf"
mount --bind "$work/resolv.conf" "$(readlink -f /etc/resolv.conf)"
name=api.socrat.alchemmist.xyz
start() {
  dnsmasq --no-daemon --user=root --group=root --no-hosts --no-resolv --bind-interfaces \
    --listen-address=127.0.0.1 --pid-file="$work/$1.pid" --port="$1" --conf-file=/dev/null "${@:2}" &
  pids+=("$!")
}
pids=(); trap 'for p in "${pids[@]}"; do kill "$p" 2>/dev/null || :; done; wait || :' EXIT
start 15355 --host-record="$name,192.0.2.41"
start 15356 --host-record="$name,192.0.2.99" --host-record=wiki.socrat.alchemmist.xyz,192.0.2.10
start 53 --cache-size=0 --server=127.0.0.1#15356 --server="/$name/127.0.0.1#15355" --server="/*.$name/#"
sleep 1
for p in "${pids[@]}"; do kill -0 "$p"; done
lookup() { getent ahostsv4 "$1" | awk '{print $1}' | sort -u; }
[[ $(lookup "$name") == 192.0.2.41 ]]
[[ $(lookup wiki.socrat.alchemmist.xyz) == 192.0.2.10 ]]
kill "${pids[0]}"; wait "${pids[0]}" || :
if getent ahostsv4 "$name" >/dev/null; then exit 1; fi
[[ $(lookup wiki.socrat.alchemmist.xyz) == 192.0.2.10 ]]
TRIAL
[[ $(sha256sum /etc/resolv.conf) == "$before" ]]
printf 'Native DNS split passed in private namespaces; host resolv.conf unchanged\n'
