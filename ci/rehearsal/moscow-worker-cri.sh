#!/usr/bin/env bash
# Disposable hosted VM ONLY. No production credentials, routes or cluster endpoints.
set -euo pipefail
arch=$(uname -m); [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && ${arch} == x86_64 ]]
version=v1.36.5-k3s1
image=rancher/k3s:${version}
unit=fixture-k3s-worker
server=fixture-k3s-control
private=$(mktemp -d); chmod 700 "${private}"
trap 'sudo systemctl stop "$unit" >/dev/null 2>&1 || true; docker rm -f "$server" >/dev/null 2>&1 || true; sudo rm -rf "$private"' EXIT
# Distinct control plane in a container, real agent in its own systemd service.
# Publish no Kubernetes ports on the VM. Use its private Docker bridge address.
docker run -d --privileged --name "${server}" "${image}" server --disable traefik --disable servicelb --disable metrics-server >/dev/null
addr=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "${server}")
k(){ docker exec "${server}" kubectl --request-timeout=5s "$@"; }
for _ in {1..60}; do k get --raw=/readyz >/dev/null 2>&1; rc=$?; if [[ ${rc} -eq 0 ]]; then break; fi; sleep 2; done
k get --raw=/readyz >/dev/null
curl -qfLsS --proto "=https" --max-time 90 https://github.com/k3s-io/k3s/releases/download/v1.36.5%2Bk3s1/k3s -o "${private}/k3s"
chmod 700 "${private}/k3s"
echo "d73847bcd3c5fccef0115b372e2f9a91f3032dc84bbf71518a4617565294d313  ${private}/k3s" | sha256sum --check
docker exec "${server}" cat /var/lib/rancher/k3s/server/node-token > "${private}/token"; chmod 600 "${private}/token"
sudo systemd-run --unit="${unit}" --property=KillMode=process --property=RemainAfterExit=no --property=Restart=always "${private}/k3s" agent --server "https://${addr}:6443" --token-file "${private}/token" --node-name fixture-worker --flannel-iface docker0
for _ in {1..60}; do k get node fixture-worker >/dev/null 2>&1; rc=$?; if [[ ${rc} -eq 0 ]]; then break; fi; sleep 2; done
k wait --for=condition=Ready node/fixture-worker --timeout=90s
mkdir "${private}/gate"; touch "${private}/gate/permit"
docker exec -i "${server}" kubectl create -f - <<YAML
apiVersion: v1
kind: Pod
metadata: {name: pinned-listener}
spec:
  nodeName: fixture-worker
  hostNetwork: true
  volumes:
    - name: gate
      hostPath: {path: "${private}/gate", type: Directory}
  containers:
    - name: listener
      image: busybox:1.36.1
      volumeMounts: [{name: gate, mountPath: /gate, readOnly: true}]
      command: [sh, -ec, 'while [ ! -f /gate/permit ]; do sleep 0.1; done; mkdir -p /tmp/site; echo isolated > /tmp/site/index.html; exec httpd -f -p 127.0.0.1:49444 -h /tmp/site']
YAML
k wait --for=condition=Ready pod/pinned-listener --timeout=120s
probe(){ body=$(curl -qfsS --noproxy '*' --max-time 2 http://127.0.0.1:49444/); [[ ${body} == isolated ]]; }
cri(){ sudo timeout 5 "${private}/k3s" crictl --timeout=3s pods --name '^pinned-listener$' --state Ready --no-trunc -q; }
original=$(cri); [[ ${original} =~ ^[0-9a-f]{64}$ ]]; probe
sudo systemctl stop "${unit}"; act=$(systemctl show "${unit}" -p ActiveState --value); [[ ${act} == inactive ]]
# Do not hide a missing runtime behind an empty sandbox list.
after=""; after=$(cri 2>/dev/null | true); cri_rc=${PIPESTATUS[0]}; if [[ ${cri_rc} -ne 0 ]]; then state=unreachable; elif [[ ${after} != "${original}" ]]; then state=changed-or-absent; else state=same; fi
probe_rc=0; probe 2>/dev/null | true; probe_rc=${PIPESTATUS[0]}; if [[ ${probe_rc} -eq 0 ]]; then serving=yes; else serving=no; fi
echo "agent stopped: CRI=${state} original listener serving=${serving}"
# Restore the SAME scheduler, never start a second listener or manually stop a sandbox.
sudo systemctl start "${unit}"; restored=""; for _ in {1..45}; do restored=$(cri 2>/dev/null); if [[ -n ${restored} ]]; then prc=0; probe | true; prc=${PIPESTATUS[0]}; if [[ ${prc} -eq 0 ]]; then break; fi; fi; sleep 2; done
restored=$(cri); [[ ${restored} =~ ^[0-9a-f]{64}$ ]]; probe; k wait --for=condition=Ready node/fixture-worker --timeout=60s
[[ ${restored} == "${original}" ]] && echo 'restored: original sandbox' || echo 'restored: replacement sandbox'
# Second phase: exercise a replacement race with kubelet still active. Identity
# and authorization below are fixture-only, not a production verifier.
uid=$(k get pod pinned-listener -o jsonpath='{.metadata.uid}')
rm "${private}/gate/permit"; probe # revocation gates NEW listeners, not the current process
cur=$(cri); [[ ${cur} == "${restored}" ]]
sudo "${private}/k3s" crictl inspectp "${restored}" | jq -e --arg uid "${uid}" --arg sid "${restored}" \
  '.status.id==$sid and .status.metadata.uid==$uid and .status.metadata.name=="pinned-listener" and .status.state=="SANDBOX_READY"' >/dev/null
sudo timeout 20 "${private}/k3s" crictl stopp "${restored}" >/dev/null
for _ in {1..60}; do replacement=$(cri); if [[ ${replacement} =~ ^[0-9a-f]{64}$ && ${replacement} != "${restored}" ]]; then break; fi; sleep 1; done
[[ ${replacement} =~ ^[0-9a-f]{64}$ && ${replacement} != "${restored}" ]]
free_listener(){ python3 - <<'PY'
import socket
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    s.bind(('127.0.0.1',49444)); s.listen(1)
PY
}
free_listener; sudo systemctl stop "${unit}"; act=$(systemctl show "${unit}" -p ActiveState --value); [[ ${act} == inactive ]]
free_listener; echo 'revoked replacement; fresh TCP listen succeeded before and after worker stop'
sudo systemctl start "${unit}"
fresh=""; for _ in {1..45}; do fresh=$(cri 2>/dev/null); if [[ ${fresh} =~ ^[0-9a-f]{64}$ ]]; then break; fi; sleep 1; done
now=$(cri); [[ ${now} == "${fresh}" && ${fresh} != "${restored}" ]]; free_listener
touch "${private}/gate/permit"
for _ in {1..30}; do prc=0; probe 2>/dev/null | true; prc=${PIPESTATUS[0]}; if [[ ${prc} -eq 0 ]]; then break; fi; sleep 1; done
probe; now=$(cri); [[ ${now} == "${fresh}" ]]; echo 'restored payload on verified replacement after explicit permit'
