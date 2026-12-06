#!/usr/bin/env bash
# Extend an already provisioned disposable timer fixture; no real client material.
set -euo pipefail
sample2=$(hostname)
sample1=$(id -u)
test "${sample2}" = lima-ingress-cni-evening && test "${sample1}" = 0 || exit 2
export KUBECONFIG=/var/tmp/real-writer.snNve0nj/k
lab=/run/relay-timer-test
test -f "${lab}/routes.yaml" && test -x /tmp/lab-awg
systemctl stop exit-watch.timer exit-watch.service
ip netns add voter-udp
ip link add voter-up type veth peer name voter-down
ip link set voter-down netns voter-udp
ip addr add 198.18.30.1/30 dev voter-up
ip link set voter-up up
ip -n voter-udp link set lo up
ip -n voter-udp addr add 198.18.30.2/30 dev voter-down
ip -n voter-udp link set voter-down up
ip -n voter-udp route add 91.189.82.238/32 via 198.18.30.1
ip netns exec voter-udp sysctl -qw net.ipv4.ip_forward=1
ip netns exec voter-udp iptables -t nat -A POSTROUTING -o voter-down -s 192.0.2.2/32 -d 91.189.82.238/32 -j MASQUERADE
iptables -I INPUT 1 -i voter-up -s 198.18.30.2 -d 91.189.82.238 -p udp -m multiport --dports 32085,32086 -j ACCEPT
cat >>"${lab}/routes.yaml" <<'YAML'
udp:
  routers:
    wg: {entryPoints: [wg], service: wg}
    awg: {entryPoints: [awg], service: awg}
  services:
    wg: {loadBalancer: {servers: [{address: '198.18.30.2:31900'}]}}
    awg: {loadBalancer: {servers: [{address: '198.18.30.2:31902'}]}}
YAML
k3s kubectl -n traefik-moscow create cm fixture-routes --from-file=routes.yaml="${lab}/routes.yaml" --dry-run=client -o yaml | k3s kubectl apply -f -
k3s kubectl -n traefik-moscow rollout restart deploy/moscow-direct-owner
k3s kubectl -n traefik-moscow rollout status deploy/moscow-direct-owner --timeout=90s
python3 - <<'PY'
import json,pathlib
root=pathlib.Path('/etc/homelab-vpn-transit');p=root/'user.json';s=json.loads(p.read_text());rows=[i for i in s['inbounds'] if i['port'] in (32085,32086)];assert len(rows)==2
for row in rows:row['settings'].update(address='198.18.30.2',port={32085:31900,32086:31902}[row['port']])
p.write_text(json.dumps(s));p=root/'failover.json';s=json.loads(p.read_text());s['fixture_udp_witness']=True;p.write_text(json.dumps(s))
PY
ip netns exec voter-udp python3 -I /tmp/moscow-wireguard-peer.py
