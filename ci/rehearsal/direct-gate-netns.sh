#!/usr/bin/env bash
# Disposable hosted Linux only. The literal production address exists ONLY on
# isolated loopback. No veth, default route, VPN credentials or external backend.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
d=$(mktemp -d); ns=fixture-direct-gate; name=fixture-direct-controller
cleanup(){ sudo systemctl stop fixture-native-xray.service >/dev/null 2>&1 || true; sudo ip netns del fixture-wg-client >/dev/null 2>&1 || true; docker rm -f "$name" >/dev/null 2>&1 || true; if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then sudo ip link del vpnfixture 2>/dev/null || true; else sudo ip netns del "$ns" || true; fi; sudo rm -rf "$d"; }; trap cleanup EXIT
img=rancher/mirrored-library-traefik@sha256:aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf
docker pull "$img" >/dev/null
src=tools/watchdog/direct-gate/main.c
if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then
 sed 's/91.189.82.238/127.0.0.77/g' "$src" > "$d/gate.c"; src=$d/gate.c
fi
cc -static -O2 -Wall -Wextra -Werror "$src" -o "$d/gate"
mkdir "$d/owner" "$d/entry"; chmod 755 "$d"; sudo touch "$d/owner/direct"
# Docker creates the private netns. Keep it alive while individual controllers are replaced.
if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then
  in_ns(){ sudo "$@"; }; addr=127.0.0.77
else
docker run -d --name "$name" --network none --read-only --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add NET_BIND_SERVICE --security-opt no-new-privileges -v "$d/gate:/run/gate:ro" -v "$d/owner:/run/vpn-owner:ro" -v "$d/entry:/entry:ro" --entrypoint /bin/sh "$img" -c 'exec sleep 240' >/dev/null
pid=$(docker inspect -f '{{.State.Pid}}' "$name"); sudo ip netns attach "$ns" "$pid"
in_ns(){ sudo ip netns exec "$ns" "$@"; }
[[ $(in_ns ls /sys/class/net | wc -l) -ge 1 ]]; [[ $(sudo ip -n "$ns" -o link show | wc -l) -eq 1 ]]; sudo ip -n "$ns" addr add 91.189.82.238/32 dev lo
addr=91.189.82.238
fi
flags=(--global.checknewversion=false --global.sendanonymoususage=false --providers.file.directory=/entry)
for spec in web:80/tcp sharedweb:443/tcp dns-tcp:32053/tcp vpn-tcp-a:32083/tcp vpn-tcp-b:32084/tcp vpn-udp-443:443/udp wg:32085/udp awg:32086/udp; do flags+=("--entrypoints.${spec%%:*}.address=$addr:${spec#*:}"); done
flags+=(--entrypoints.websecure.address=127.0.0.1:49544/tcp)
start(){ docker exec -d "$name" /bin/sh -c 'exec /run/gate "$@" >/proc/1/fd/1 2>/proc/1/fd/2' sh "${flags[@]}"; }
check(){ in_ns python3 ci/rehearsal/direct-gate-netns.py "$1" "$2" "$addr"; }
owner(){ docker top "$name" -eo pid,comm |awk '$2=="traefik"{print $1}'; }
wait_owner(){ for _ in {1..30}; do if p=$(owner) && [[ $p =~ ^[0-9]+$ ]] && check owned "$p" >/dev/null 2>&1; then return; fi; sleep .3; done; return 1; }
# Kernel WireGuard with disposable peers: the client UDP socket is born in
# the isolated relay namespace, but its plaintext interface lives separately.
command -v wg >/dev/null || { sudo apt-get -qq update; sudo apt-get -qq install -y wireguard-tools; }
umask 077; wg genkey > "$d/server.key"; server_key=$(wg pubkey < "$d/server.key")
cat > "$d/entry/wg.yml" <<'YAML'
udp:
  routers:
    tunnel: {entryPoints: [wg], service: tunnel}
  services:
    tunnel: {loadBalancer: {servers: [{address: '127.0.0.1:49885'}]}}
YAML
chmod 644 "$d/entry/wg.yml"
in_ns ip link add vpnfixture type wireguard; in_ns wg set vpnfixture private-key "$d/server.key" listen-port 49885
in_ns ip addr add 192.0.2.1/24 dev vpnfixture; in_ns ip link set vpnfixture up
sudo ip netns add fixture-wg-client; client(){ sudo ip netns exec fixture-wg-client "$@"; }
vpn_payload(){
  wg genkey > "$d/client.key"; local pub; pub=$(wg pubkey < "$d/client.key")
  in_ns ip link add vpnclient type wireguard; in_ns ip link set vpnclient netns fixture-wg-client
  client wg set vpnclient private-key "$d/client.key" peer "$server_key" allowed-ips 192.0.2.1/32 endpoint "$addr":32085
  in_ns wg set vpnfixture peer "$pub" allowed-ips 192.0.2.2/32
  client ip addr add 192.0.2.2/24 dev vpnclient; client ip link set vpnclient up
  in_ns timeout 6 tcpdump -lnni any -c 16 'udp port 32085 or udp port 49885 or icmp' > "$d/trace" 2>/dev/null & local cap=$!
  sleep .2
  if ! client ping -n -c 1 -W 4 -s 1000 192.0.2.1; then
    wait "$cap" || true; cat "$d/trace"; docker logs "$name" 2>&1 | tail -10
    client ip route get 192.0.2.1; in_ns ip route get 91.189.82.238; return 1
  fi
  wait "$cap" || true
  client wg show vpnclient latest-handshakes | awk 'NF==2 && $2>0{ok++} END{exit ok!=1}'
  client ip link del vpnclient; in_ns wg set vpnfixture peer "$pub" remove
  echo "fresh authenticated 1000-byte tunnel payload: $1"
}
# Use only the public release if its executable matches production byte-for-byte.
curl -qfsSL --proto '=https' --max-time 60 https://github.com/XTLS/Xray-core/releases/download/v26.10.21/Xray-linux-64.zip -o "$d/xray.zip"
unzip -p "$d/xray.zip" xray > "$d/xray"; chmod 755 "$d/xray"
echo "a27e3f95ab6ce270956d0cecd32eda4686a811afc71c64a6a734a3dede14883e  $d/xray" | sha256sum --check
cat > "$d/native.json" <<JSON
{"inbounds":[{"listen":"$addr","port":32085,"protocol":"dokodemo-door","settings":{"address":"127.0.0.1","port":49885,"network":"udp"}}],"outbounds":[{"protocol":"freedom"}]}
JSON
if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then
  # Separate evidence from the unchanged public-address fixture. Only the
  # compile-time public address changes, to loopback on this disposable VM.
  python3 ci/rehearsal/worker-gate-pod.py "$d" "$img" "${flags[@]}" | docker exec -i fixture-k3s-control kubectl create -f -
  k(){ docker exec fixture-k3s-control kubectl --request-timeout=5s "$@"; }
  cr(){ sudo "$FIXTURE_K3S" crictl --timeout=5s "$@"; }
  sand(){ cr pods --name '^fixture-direct$' --state Ready --no-trunc -q; }
  owner(){ local cid; cid=$(cr ps --pod "$(sand)" --name '^direct$' -q); [[ -n $cid ]] && cr inspect "$cid" | jq -er '.info.pid'; }
  k wait --for=condition=Ready pod/fixture-direct --timeout=120s
  uid=$(k get pod fixture-direct -o jsonpath='{.metadata.uid}'); sid=$(sand); [[ $sid =~ ^[0-9a-f]{64}$ ]]
  wait_owner; check owned "$p"; vpn_payload direct
  # Only fixture boundary adapters vary; Python drives both ownership changes.
  { echo '#!/usr/bin/env bash'; echo 'set -euo pipefail'; declare -p d addr server_key FIXTURE_K3S uid; declare -f cr sand owner check in_ns client vpn_payload; cat <<'SH'
case "$1" in
payload) vpn_payload controller ;;
free) check free 0 ;;
claim) s=$(sand); [[ $s =~ ^[0-9a-f]{64}$ ]]; p=$(owner); check owned "$p" >&2
       cr inspectp "$s" | jq -e --arg uid "$uid" '.status.metadata.uid==$uid and .status.state=="SANDBOX_READY"' >/dev/null
       [[ $(sand) == "$s" && $(owner) == "$p" ]]; echo "$s" ;;
*) exit 2;;
esac
SH
  } > "$d/fixture-io"; chmod 700 "$d/fixture-io"
  printf '[Service]\nType=exec\nExecStart=%s/xray run -config %s/native.json\n' "$d" "$d" | sudo tee /run/systemd/system/fixture-native-xray.service >/dev/null
  sudo systemctl daemon-reload
  sudo env RUNNER_ENVIRONMENT=github-hosted python3 ci/rehearsal/worker-relay-controller.py "$d" "$FIXTURE_K3S"
  sudo rm /run/systemd/system/fixture-native-xray.service; sudo systemctl daemon-reload; exit 0
else
start; wait_owner; check owned "$p"; vpn_payload direct; sudo rm "$d/owner/direct"; check owned "$p"; [[ $(owner) == "$p" ]]; sudo kill -TERM "$p"
for _ in {1..40}; do [[ -z $(owner) ]] && break; sleep .3; done; [[ -z $(owner) ]]; start; sleep 1
[[ $(docker top "$name" -eo pid,comm|awk '$2=="gate"{n++} END{print n+0}') == 1 ]]; check free 0
fi
nsprop=(); if [[ ${INTEGRATED_WORKER:-0} != 1 ]]; then nsprop+=(--property="NetworkNamespacePath=/run/netns/$ns"); fi
sudo systemd-run --unit fixture-native-xray --property=Type=exec "${nsprop[@]}" "$d/xray" run -config "$d/native.json"
for _ in {1..20}; do [[ $(in_ns ss -Hlun 'sport = :32085' |wc -l) == 1 ]] && break; sleep .1; done
vpn_payload native-xray
mkdir "$d/coordinator"
coproc WITNESS { python3 -u -c 'import sys; from pathlib import Path; from tools.watchdog.runtime.coordinator import serve; sys.exit(serve(Path(sys.argv[1]),"socrat-4",sys.stdin.buffer,sys.stdout.buffer))' "$d/coordinator"; }
witness_pid=$WITNESS_PID; read -r -t 5 ack <&"${WITNESS[0]}"; [[ $ack == LOCKED && $(cat "$d/coordinator/transition.claim") == socrat-4 ]]
sudo systemctl stop fixture-native-xray.service; check free 0
sudo touch "$d/owner/direct"
if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then
  sudo systemctl start fixture-k3s-worker
  k wait --for=condition=Ready node/fixture-worker --timeout=90s
fi
wait_owner; check owned "$p"; vpn_payload returned-direct
if [[ ${INTEGRATED_WORKER:-0} == 1 ]]; then
  [[ $(sand) != "$sid" && $(owner) == "$p" && $(k get pod fixture-direct -o jsonpath='{.metadata.uid}') == "$uid" ]]
fi
printf 'COMMIT\n' >&"${WITNESS[1]}"; read -r -t 5 ack <&"${WITNESS[0]}"; [[ $ack == RELEASED ]]; wait "$witness_pid"; [[ ! -e $d/coordinator/transition.claim ]]
echo 'fixture coordinator released after confirmed direct payload'
