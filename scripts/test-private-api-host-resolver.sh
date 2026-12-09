#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$(dirname "$0")/../tests/fixtures/private-api-dns/socrat-1-split.conf" "${work}/split.conf"
before=$(sha256sum /etc/resolv.conf)
unshare --user --map-root-user --mount --propagation private --net --fork bash -s -- "${work}" <<'TRIAL'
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
  local addr=$1 port=$2
  shift 2
  dnsmasq --no-daemon --user=root --group=root --no-hosts --no-resolv --bind-interfaces \
    --listen-address="$addr" --pid-file="$work/$addr-$port.pid" --port="$port" "$@" 2>"$work/$addr-$port.log" &
  last=$!
  pids+=("$last")
}
pids=(); trap 'for p in "${pids[@]}"; do kill -CONT "$p" 2>/dev/null || :; kill "$p" 2>/dev/null || :; done; wait || :' EXIT
peers=(10.250.0.1 10.250.0.3 10.250.0.2)
declare -A running
for peer in "${peers[@]}"; do ip addr add "$peer/32" dev trial0; done
start 127.0.0.1 15356 --conf-file=/dev/null --host-record="$name,192.0.2.99" --host-record=wiki.socrat.alchemmist.xyz,192.0.2.10
start 127.0.0.1 53 --conf-file="$work/split.conf" --log-queries --cache-size=0 --server=127.0.0.1#15356
forwarder=$last
lookup() { getent ahostsv4 "$1" | awk '{print $1}' | sort -u; }
previous=7
for mask in 7 6 5 3 4 2 1 0 7; do
  for i in 0 1 2; do
    peer=${peers[i]}
    if ((mask & (1 << i))); then
      if [[ -z ${running[$peer]:-} ]]; then
        start "$peer" 53 --conf-file=/dev/null --host-record="$name,192.0.2.41"
        running[$peer]=$last
      fi
    elif [[ -n ${running[$peer]:-} ]]; then
      kill "${running[$peer]}"; wait "${running[$peer]}" || :; unset 'running[$peer]'
    fi
  done
  sleep .2
  for p in "${running[@]}"; do kill -0 "$p"; done
  if ((previous == 0)); then
    for _ in {1..15}; do [[ $(lookup "$name") == 192.0.2.41 ]] && break; sleep 1; done
  fi
  previous=$mask
  if ((mask)); then
    [[ $(lookup "$name") == 192.0.2.41 ]] || { cat "$work/127.0.0.1-53.log"; exit 1; }
  else
    if getent ahostsv4 "$name" >/dev/null; then exit 1; fi
  fi
  [[ $(lookup wiki.socrat.alchemmist.xyz) == 192.0.2.10 ]]
  printf 'Private upstream mask %s passed\n' "$mask"
done
stale=${peers[0]}
kill "${running[$stale]}"; wait "${running[$stale]}" || :
start "$stale" 53 --conf-file=/dev/null --host-record="$name,192.0.2.42"
running[$stale]=$last
sleep .2
for peer in "${peers[@]}"; do
  expected=192.0.2.41; [[ $peer != "$stale" ]] || expected=192.0.2.42
  [[ $(dig +short +tries=1 +time=1 @"$peer" "$name" A) == "$expected" ]]
done
slow=("${running[${peers[1]}]}" "${running[${peers[2]}]}")
kill -STOP "${slow[@]}"
(sleep .35; kill -CONT "${slow[@]}") & resume=$!
observed=$(lookup "$name"); wait "$resume"
[[ $observed == 192.0.2.42 ]]
printf 'Fast stale A won despite two correct sources\n'
kill "$forwarder"; wait "$forwarder" || :
grep -Fvx "server=/$name/$stale" "$work/split.conf" >"$work/admitted.conf"
start 127.0.0.1 53 --conf-file="$work/admitted.conf" --cache-size=0 --server=127.0.0.1#15356
sleep .2; kill -0 "$last"
[[ $(dig +short +tries=1 +time=1 @"$stale" "$name" A) == 192.0.2.42 ]]
for _ in {1..5}; do [[ $(lookup "$name") == 192.0.2.41 ]]; done
[[ $(lookup wiki.socrat.alchemmist.xyz) == 192.0.2.10 ]]
printf 'After explicit exclusion: five current answers; stale source still online\n'

TRIAL
after=$(sha256sum /etc/resolv.conf)
[[ ${after} == "${before}" ]]
printf 'Native DNS split passed in private namespaces; host resolv.conf unchanged\n'
