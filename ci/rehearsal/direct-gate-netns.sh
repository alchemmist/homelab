#!/usr/bin/env bash
# Disposable hosted Linux only. The literal production address exists ONLY on
# isolated loopback. No veth, default route, VPN credentials or external backend.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
d=$(mktemp -d); ns=fixture-direct-gate; name=fixture-direct-controller
cleanup(){ docker rm -f "${name}" >/dev/null 2>&1 || true; sudo ip netns del "${ns}" || true; sudo rm -rf "${d}"; }; trap cleanup EXIT
img=rancher/mirrored-library-traefik@sha256:aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf
docker pull "${img}" >/dev/null
cc -static -O2 -Wall -Wextra -Werror tools/watchdog/direct-gate/main.c -o "${d}/gate"
mkdir "${d}/owner" "${d}/entry"; chmod 755 "${d}"; sudo touch "${d}/owner/direct"
# Docker creates the private netns. Keep it alive while individual controllers are replaced.
docker run -d --name "${name}" --network none --read-only --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add NET_BIND_SERVICE --security-opt no-new-privileges -v "${d}/gate:/run/gate:ro" -v "${d}/owner:/run/vpn-owner:ro" -v "${d}/entry:/entry:ro" --entrypoint /bin/sh "${img}" -c 'exec sleep 240' >/dev/null
pid=$(docker inspect -f '{{.State.Pid}}' "${name}"); sudo ip netns attach "${ns}" "${pid}"
in_ns(){ sudo ip netns exec "${ns}" "$@"; }
r=$(in_ns ls /sys/class/net | wc -l); (( r >= 1 )); r=$(sudo ip -n "${ns}" -o link show | wc -l); (( r == 1 )); sudo ip -n "${ns}" addr add 91.189.82.238/32 dev lo
flags=(--global.checknewversion=false --global.sendanonymoususage=false --providers.file.directory=/entry)
for spec in web:80/tcp sharedweb:443/tcp dns-tcp:32053/tcp vpn-tcp-a:32083/tcp vpn-tcp-b:32084/tcp vpn-udp-443:443/udp wg:32085/udp awg:32086/udp; do flags+=("--entrypoints.${spec%%:*}.address=91.189.82.238:${spec#*:}"); done
flags+=(--entrypoints.websecure.address=127.0.0.1:49544/tcp)
start(){ docker exec -d "${name}" /run/gate "${flags[@]}"; }
check(){ in_ns python3 ci/rehearsal/direct-gate-netns.py "$1" "$2"; }
owner(){ docker top "${name}" -eo pid,comm |awk '$2=="traefik"{print $1}'; }
probe_owner(){ check owned "$1" >/dev/null 2>&1; }
wait_owner(){ p=""; for _ in {1..30}; do p=$(owner); if [[ ${p} =~ ^[0-9]+$ ]]; then probe_owner "${p}"; ok=$?; if [[ ${ok} -eq 0 ]]; then return; fi; fi; sleep .3; done; return 1; }
start; wait_owner; check owned "${p}"; sudo rm "${d}/owner/direct"; check owned "${p}"; o=$(owner); [[ "${o}" == "${p}" ]]; sudo kill -TERM "${p}"
start; sleep 1; g=0; for _ in {1..40}; do g=$(docker top "${name}" -eo pid,comm|awk '$2=="gate"{n++} END{print n+0}'); if [[ ${g} == 1 ]]; then break; fi; sleep .3; done; [[ ${g} == 1 ]]; check free 0
sudo touch "${d}/owner/direct"; wait_owner; check owned "${p}"
