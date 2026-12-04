#!/usr/bin/env bash
# Disposable hosted VM ONLY. No production credentials, routes or cluster endpoints.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $(uname -m) == x86_64 ]]
version=v1.36.5-k3s1
image=rancher/k3s:$version
unit=fixture-k3s-worker
server=fixture-k3s-control
private=$(mktemp -d); chmod 700 "$private"
trap 'sudo systemctl stop "$unit" >/dev/null 2>&1 || true; docker rm -f "$server" >/dev/null 2>&1 || true; sudo rm -rf "$private"' EXIT
# Distinct control plane in a container, real agent in its own systemd service.
# Publish no Kubernetes ports on the VM. Use its private Docker bridge address.
docker run -d --privileged --name "$server" "$image" server --disable traefik --disable servicelb --disable metrics-server >/dev/null
addr=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$server")
k(){ docker exec "$server" kubectl --request-timeout=5s "$@"; }
for _ in {1..60}; do if k get --raw=/readyz >/dev/null 2>&1; then break; fi; sleep 2; done
k get --raw=/readyz >/dev/null
curl -qfLsS --proto "=https" --max-time 90 https://github.com/k3s-io/k3s/releases/download/v1.36.5%2Bk3s1/k3s -o "$private/k3s"
chmod 700 "$private/k3s"
echo "d73847bcd3c5fccef0115b372e2f9a91f3032dc84bbf71518a4617565294d313  $private/k3s" | sha256sum --check
docker exec "$server" cat /var/lib/rancher/k3s/server/node-token > "$private/token"; chmod 600 "$private/token"
sudo systemd-run --unit="$unit" --property=KillMode=process --property=RemainAfterExit=no --property=Restart=always "$private/k3s" agent --server "https://$addr:6443" --token-file "$private/token" --node-name fixture-worker --flannel-iface docker0
for _ in {1..60}; do if k get node fixture-worker >/dev/null 2>&1; then break; fi; sleep 2; done
k wait --for=condition=Ready node/fixture-worker --timeout=90s
docker exec -i "$server" kubectl create -f - <<'YAML'
apiVersion: v1
kind: Pod
metadata: {name: pinned-listener}
spec:
  nodeName: fixture-worker
  hostNetwork: true
  containers:
    - name: listener
      image: busybox:1.36.1
      command: [sh, -ec, 'mkdir -p /tmp/site; echo isolated > /tmp/site/index.html; exec httpd -f -p 127.0.0.1:49444 -h /tmp/site']
YAML
k wait --for=condition=Ready pod/pinned-listener --timeout=120s
probe(){ [[ $(curl -qfsS --noproxy '*' --max-time 2 http://127.0.0.1:49444/) == isolated ]]; }
cri(){ sudo timeout 5 "$private/k3s" crictl --timeout=3s pods --name '^pinned-listener$' --state Ready --no-trunc -q; }
original=$(cri); [[ $original =~ ^[0-9a-f]{64}$ ]]; probe
sudo systemctl stop "$unit"; [[ $(systemctl show "$unit" -p ActiveState --value) == inactive ]]
# Do not hide a missing runtime behind an empty sandbox list.
if after=$(cri 2>/dev/null); then [[ $after != "$original" ]] && state=changed-or-absent || state=same; else state=unreachable; fi
if probe 2>/dev/null; then serving=yes; else serving=no; fi
echo "agent stopped: CRI=$state original listener serving=$serving"
# Restore the SAME scheduler, never start a second listener or manually stop a sandbox.
sudo systemctl start "$unit"; for _ in {1..45}; do if restored=$(cri 2>/dev/null) && [[ -n $restored ]] && probe; then break; fi; sleep 2; done
restored=$(cri); [[ $restored =~ ^[0-9a-f]{64}$ ]]; probe; k wait --for=condition=Ready node/fixture-worker --timeout=60s
[[ $restored == "$original" ]] && echo 'restored: original sandbox' || echo 'restored: replacement sandbox'
