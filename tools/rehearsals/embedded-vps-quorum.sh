#!/bin/bash
# Fresh isolated target topology, not a production migration or restore command.
set -euo pipefail
# Capture a deliberately fallible probe without disabling errexit inside it.
probe_status() {
  set +e
  (
    set -e
    "$@"
  )
  probe_rc=$?
  set -e
}
sample36=$(hostname)
[[ ${sample36} == lima-ingress-cni-evening && ${EUID} == 0 ]] || exit 2
[[ $# == 0 || ($# == 1 && ($1 == --restart-voters || $1 == --supervised-restart || $1 == --restore-snapshot || $1 == --shift-vote)) ]] || exit 2
supervised=false
[[ ${1:-} != --supervised-restart ]] || supervised=true
nodes=(0 2 4 8 9)
joins=(2 4)
if [[ ${1:-} == --shift-vote ]]; then
  nodes+=(1)
  joins=(1 2 4)
fi
umask 077
d=$(mktemp -d /var/tmp/embedded-vps.XXXXXXXX)
declare -A pid
bridge=qg-vps-lab
ip link add "${bridge}" type bridge
agent_unit="qg-agent-${d##*.}"
cleanup() {
  systemctl stop "${agent_unit}-xray" >/dev/null 2>&1 || :
  if [[ -d ${d}/role4 ]]; then unset 'pid[4]'; fi
  systemctl stop "${agent_unit}-promote" >/dev/null 2>&1 || :
  if ${supervised}; then for i in 0 2 4; do
    systemctl stop "${agent_unit}-s${i}" >/dev/null 2>&1 || :
    unset 'pid[$i]'
  done; fi
  systemctl stop "${agent_unit}" >/dev/null 2>&1 || :
  for i in 6 4 2 1 0; do if [[ -v pid[${i}] ]]; then kill -- "-${pid[${i}]}" 2>/dev/null || :; fi; done
  for i in 6 4 2 1 0; do if [[ -v pid[${i}] ]]; then wait "${pid[${i}]}" || :; fi; done
  for i in "${nodes[@]}"; do
    ip link del "qgeb${i}" 2>/dev/null || :
    ip netns del "qg-vps-${i}" || :
  done
  if [[ ${1:-} == --restore-snapshot || -e "${d}/restore-ns" ]]; then ip netns del qg-vps-6 || :; fi
  ip link del "${bridge}"
  rm -rf -- "${d}"
}
trap cleanup EXIT
ip link set "${bridge}" up
ns() {
  local i=$1
  shift
  ip netns exec "qg-vps-${i}" "$@"
}
for i in "${nodes[@]}"; do
  ip netns add "qg-vps-${i}"
  ip link add "qgeb${i}" type veth peer name "qge${i}"
  ip link set "qge${i}" netns "qg-vps-${i}"
  ip link set "qgeb${i}" master "${bridge}"
  ip link set "qgeb${i}" up
  ns "${i}" ip link set lo up
  ns "${i}" ip link set "qge${i}" up
  ns "${i}" ip addr add "192.0.2.$((i + 10))/24" dev "qge${i}"
  ns "${i}" ip route add default dev "qge${i}"
done
ctl=$(find /var/tmp/etcd-tools.* -name etcdctl -type f | head -1)
[[ -x ${ctl} ]]
cat >"${d}/ns-start" <<'SHNS'
set -eu
mount --make-rprivate /
mount -t tmpfs tmpfs /run
for p in /etc/rancher /var/lib/rancher;do mkdir -p "$p";mount -t tmpfs tmpfs "$p";done
exec k3s server "$@"
SHNS
start() {
  local i=$1
  shift
  mkdir -p "${d}/${i}"
  local cmd=(ip netns exec "qg-vps-${i}" unshare -m bash "${d}/ns-start" --disable-agent --node-name="fixture-${i}" --node-ip="192.0.2.$((i + 10))" --advertise-address="192.0.2.$((i + 10))" --tls-san="192.0.2.$((i + 10))" --data-dir="${d}/${i}" --write-kubeconfig="${d}/k${i}" "--disable=traefik,servicelb,metrics-server,coredns,local-storage" "$@")
  if ${supervised}; then
    systemd-run --collect --unit="${agent_unit}-s${i}" -p Restart=always -p RestartSec=5 -p StartLimitIntervalSec=10 -p StartLimitBurst=5 -p KillMode=process -p TimeoutStartSec=infinity -p TimeoutStopSec=90 -p "StandardOutput=append:${d}/log${i}" -p "StandardError=append:${d}/log${i}" "${cmd[@]}"
    pid[${i}]=$(systemctl show "${agent_unit}-s${i}" -p MainPID --value)
    [[ ${pid[${i}]} -gt 1 ]]
  else
    setsid "${cmd[@]}" >"${d}/log${i}" 2>&1 &
    pid[${i}]=$!
  fi
}
k() {
  local i=$1
  shift
  ns 9 k3s kubectl --server="https://192.0.2.$((i + 10)):6443" --kubeconfig="${d}/k0" --request-timeout=4s "$@"
}
et() {
  local i=$1
  shift
  local cert="${d}/${i}/server/tls/etcd"
  ns "${i}" "${ctl}" --endpoints=https://127.0.0.1:2379 --cacert="${cert}/server-ca.crt" --cert="${cert}/client.crt" --key="${cert}/client.key" --command-timeout=4s "$@"
}
ready() {
  local i=$1
  for _ in {1..70}; do
    if result=$(ip netns exec qg-vps-9 k3s kubectl --server="https://192.0.2.$((i + 10)):6443" --kubeconfig="${d}/k0" --request-timeout=4s get --raw=/readyz 2>/dev/null) && [[ ${result} == ok ]]; then return; fi
    sleep 1
  done
  echo "API ${i} not ready" >&2
  return 1
}
voters() { et "$1" member list -w json | python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert len(r)==int(sys.argv[1]) and all(not x.get("isLearner") and x["name"] for x in r)' "$2"; }
members() { et "$1" member list -w json | python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert all(len(x["peerURLs"])==1 and not x.get("isLearner") and x["name"] for x in r);print(json.dumps({x["peerURLs"][0]:format(x["ID"],"x") for x in r},sort_keys=True))'; }
cat >"${d}/agent-start" <<'AGENT'
set -eu
base=$1;role=$2;shift 2
mount --make-rprivate /
# ip netns exec remounts sysfs and hides its cgroup2 submount.
mountpoint -q /sys/fs/cgroup || mount -t cgroup2 none /sys/fs/cgroup
for p in /run/k3s /run/flannel;do mkdir -p "$p";mount -t tmpfs tmpfs "$p";done
mkdir -p /etc/rancher /var/lib/rancher /var/lib/kubelet
mount --bind "$base/etc" /etc/rancher
mount -t tmpfs tmpfs /var/lib/rancher
mount --bind "$base/kubelet" /var/lib/kubelet
exec k3s "$role" "$@"
AGENT
wg_fixture() {
  local i
  for i in 4 9; do
    wg genkey >"${d}/key${i}"
    wg pubkey <"${d}/key${i}" >"${d}/pub${i}"
    ns "${i}" ip link add testwg type wireguard
    ns "${i}" ip addr add "198.18.11.${i}/24" dev testwg
    ns "${i}" wg set testwg private-key "${d}/key${i}" listen-port 32985
    ns "${i}" ip link set testwg up
  done
  sample35=$(cat "${d}/pub9")
  ns 4 wg set testwg peer "${sample35}" allowed-ips 198.18.11.9/32
  sample34=$(cat "${d}/pub4")
  ns 9 wg set testwg peer "${sample34}" endpoint "192.0.2.14:32985" allowed-ips 198.18.11.4/32
  ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
}
# Optional pinned native userspace owner on 4, with both test backends on 2.
# Guest-only fixture artifacts staged from the chart-pinned image before entry.
xray_start() {
  [[ ${LAB_SHIFT_XRAY:-0} == 1 ]] || return 0
  [[ -x /var/tmp/shift-xray-fixture/xray && -x /tmp/lab-awg && -f /run/shift-xray/peer.py ]]
  ns 4 ip addr add 91.189.82.238/32 dev lo
  ns 2 ip route add 91.189.82.238/32 via "192.0.2.14"
  ns 2 sysctl -qw net.ipv4.ip_forward=1
  ns 2 iptables -t nat -A POSTROUTING -o qge2 -s 192.0.2.2/32 -d 91.189.82.238/32 -j MASQUERADE
  python3 - "${d}/xray.json" <<'PYCFG'
import json,sys
from pathlib import Path
rows=[{'listen':'91.189.82.238','port':port,'protocol':'dokodemo-door','settings':{'address':'192.0.2.12','port':target,'network':proto}} for proto,port,target in [('tcp',80,31900),('tcp',443,31900),('tcp',32053,31900),('tcp',32083,31900),('tcp',32084,31900),('udp',443,31900),('udp',32085,31900),('udp',32086,31902)]]
Path(sys.argv[1]).write_text(json.dumps({'inbounds':rows,'outbounds':[{'protocol':'freedom'}]}))
PYCFG
  install -m0444 /dev/null "${d}/serving.lock"
  systemd-run --collect --unit="${agent_unit}-xray" ip netns exec qg-vps-4 flock --no-fork --nonblock "${d}/serving.lock" /var/tmp/shift-xray-fixture/xray run -config "${d}/xray.json"
  xpid=$(systemctl show "${agent_unit}-xray" -p MainPID --value)
  [[ ${xpid} -gt 1 ]]
  for _ in {1..50}; do
    [[ /proc/${xpid}/exe -ef /var/tmp/shift-xray-fixture/xray ]] && break
    sleep .1
  done
  # Type=simple can report running before Xray has parsed all listeners.
  for _ in {1..100}; do
    ip netns exec qg-vps-4 ss -Hlnup sport = :32086 | grep -F "pid=${xpid}," >/dev/null && break
    kill -0 "${xpid}" || return 1
    sleep .1
  done

}
xray_probe() {
  [[ ${LAB_SHIFT_XRAY:-0} == 1 ]] || return 0
  sample33=$(systemctl show "${agent_unit}-xray" -p MainPID --value)
  [[ /proc/${xpid}/exe -ef /var/tmp/shift-xray-fixture/xray && ${sample33} == "${xpid}" ]]
  python3 - "${xpid}" "${d}/serving.lock" <<'PYLOCK'
import os,sys,pathlib
s=os.stat(sys.argv[2]);rows=[r.split() for r in pathlib.Path('/proc/locks').read_text().splitlines()];assert any(len(r)==8 and r[1:5]==['FLOCK','ADVISORY','WRITE',sys.argv[1]] and tuple(int(t,b) for t,b in zip(r[5].split(':'),(16,16,10)))==(os.major(s.st_dev),os.minor(s.st_dev),s.st_ino) for r in rows)
PYLOCK
  for port in 32085 32086; do ns 4 ss -Hlnup sport = ":${port}" | grep -F "pid=${xpid}," >/dev/null; done
  ns 4 python3 -I - "${agent_unit}-xray.service" "${d}/serving.lock" "${xpid}" <<'PYVERIFY'
import os,sys,time
sys.path.insert(0,'/run/shift-xray/runtime');import voter_cycle as v
v.r.NATIVE=sys.argv[1];st=os.stat(sys.argv[2]);pin=dict(owner_device=st.st_dev,owner_inode=st.st_ino);args=('/var/tmp/shift-xray-fixture/xray','91.189.82.238');start=time.monotonic();assert v.native_owner(pin,*args)==sys.argv[3];print(f'Full native census accepted in {time.monotonic()-start:.3f}s');pin['owner_inode']+=1
try:v.native_owner(pin,*args)
except RuntimeError:pass
else:raise AssertionError('wrong pin accepted')
PYVERIFY
  ns 2 python3 -I /run/shift-xray/peer.py
  echo 'Same native Xray PID, exclusive inode and UDP owners; fresh client WG/AWG through 4 to backends on 2'
}
start 0 --cluster-init
ready 0
count=1
for i in "${joins[@]}"; do
  count=$((count + 1))
  flags=()
  if [[ ${i} == 2 ]]; then flags+=(--disable-apiserver --disable-controller-manager --disable-scheduler); fi
  if [[ ${1:-} == --shift-vote && ${i} == 4 ]]; then
    ready 1
    k 1 create cm retained-api-canary --from-literal=value=before-demotion
    retained_uid=$(k 1 get cm retained-api-canary -o jsonpath='{.metadata.uid}')
    [[ -n ${retained_uid} ]]
    voters 0 3
    original=$(members 0)
    k 0 create cm original-canary --from-literal=value=three-voters
    original_uid=$(k 0 get cm original-canary -o jsonpath='{.metadata.uid}')
    [[ -n ${original_uid} ]]
    ns 0 k3s etcd-snapshot save --data-dir="${d}/0" --node-name=fixture-0 --name=before-shift --snapshot-compress >"${d}/snapshot.log" 2>&1
    snaps=("${d}"/0/server/db/snapshots/before-shift-*)
    [[ ${#snaps[@]} == 1 && -s ${snaps[0]} ]]
  fi
  install -m0600 "${d}/0/server/token" "${d}/join${i}"
  if [[ ${1:-} == --shift-vote && ${i} == 4 ]]; then
    mkdir -p "${d}/role4/etc" "${d}/role4/kubelet"
    wg_fixture
    role4() {
      local role=$1
      shift
      systemd-run --collect --unit="${agent_unit}-promote" -p Delegate=yes -p KillMode=control-group ip netns exec qg-vps-4 unshare -m bash "${d}/agent-start" "${d}/role4" "${role}" --server="https://192.0.2.10:6443" --token-file="${d}/join4" --node-name=fixture-4 --node-ip="192.0.2.14" --flannel-iface=qge4 --snapshotter=native --data-dir="${d}/4" "$@"
    }
    role4 agent
    for _ in {1..75}; do
      sample32=$(ip netns exec qg-vps-9 k3s kubectl --server=https://192.0.2.10:6443 --kubeconfig="${d}/k0" --request-timeout=4s get node fixture-4 -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) || sample32=
      if [[ ${sample32} == True ]]; then break; fi
      sleep 1
    done
    k 0 wait --for=condition=Ready node/fixture-4 --timeout=10s
    worker_uid=$(k 0 get node fixture-4 -o jsonpath='{.metadata.uid}')
    [[ -n ${worker_uid} && -s ${d}/role4/etc/node/password && ! -d ${d}/4/server/db/etcd ]]
    worker_pass=$(sha256sum "${d}/role4/etc/node/password")
    worker_pid=$(systemctl show "${agent_unit}-promote" -p MainPID --value)
    [[ ${worker_pid} -gt 1 ]]
    xray_start
    xray_probe
    ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
    systemctl stop "${agent_unit}-promote"
    [[ ! -e /proc/${worker_pid} ]]
    xray_probe
    ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
    role4 server --advertise-address="192.0.2.14" --tls-san="192.0.2.14" --write-kubeconfig="${d}/k4" --disable=traefik,servicelb,metrics-server,coredns,local-storage
    pid[4]=$(systemctl show "${agent_unit}-promote" -p MainPID --value)
    [[ ${pid[4]} -gt 1 && ${pid[4]} != "${worker_pid}" ]]
  else
    start "${i}" --server="https://192.0.2.10:6443" --token-file="${d}/join${i}" "${flags[@]}"
  fi
  for _ in {1..75}; do
    probe_status voters 0 "${count}" >/dev/null 2>&1
    if ((probe_rc == 0)); then break; fi
    sleep 1
  done
  voters 0 "${count}" # Membership on 0 can precede the joining server exposing its own TLS
  # client listener. Wait for local read readiness before the health window.
  for _ in {1..45}; do
    probe_status et "${i}" endpoint status >/dev/null 2>&1
    if ((probe_rc == 0)); then break; fi
    sleep 1
  done
  for _ in {1..3}; do
    et "${i}" endpoint health
    sleep 1
  done
done
if [[ ${1:-} == --shift-vote ]]; then
  # Lab member IDs come only from the isolated TLS-authenticated etcd. Do
  # not generalize this fixture into a production membership command.
  ready 4
  sample31=$(k 4 get node fixture-4 -o jsonpath='{.metadata.uid}')
  sample30=$(sha256sum "${d}/role4/etc/node/password")
  [[ ${sample31} == "${worker_uid}" && ${sample30} == "${worker_pass}" ]]
  k 4 wait --for=condition=Ready node/fixture-4 --timeout=45s
  for _ in {1..45}; do
    sample29=$(ip netns exec qg-vps-9 k3s kubectl --server=https://192.0.2.14:6443 --kubeconfig="${d}/k0" --request-timeout=4s get node fixture-4 -o 'jsonpath={.metadata.labels.node-role\.kubernetes\.io/etcd}') || sample29=
    if [[ ${sample29} == true ]]; then break; fi
    sleep 1
  done
  sample28=$(k 4 get node fixture-4 -o 'jsonpath={.metadata.labels.node-role\.kubernetes\.io/etcd}')
  [[ ${sample28} == true ]]
  ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
  xray_probe
  echo 'Former worker now Ready voter/API: same Node UID/password, changed K3s PID, separate WG still serving'
  ready 4
  k 4 create cm promoted-canary --from-literal=value=four-voters

  map=$(members 0)
  python3 -c 'import json,sys;a,b=map(json.loads,sys.argv[1:]);assert len(a)==3 and a.items()<=b.items() and set(b)-set(a)=={"https://192.0.2.14:2380"}' "${original}" "${map}"
  peer_ids=$(python3 -c 'import sys,json;m=json.loads(sys.argv[1]);assert set(m)=={"https://192.0.2.%d:2380"%n for n in (10,11,12,14)} and len(set(m.values()))==4;print(m["https://192.0.2.11:2380"],m["https://192.0.2.10:2380"])' "${map}")
  read -r old replacement <<<"${peer_ids}"
  # Require member 4 to have applied at least a post-promotion commit, not
  # merely to be listed. Keep all four live throughout this preflight.
  index=$(et 0 endpoint status -w json | python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["Status"]["raftAppliedIndex"])')
  for _ in {1..5}; do
    for v in 0 1 2 4; do
      sample26=$(members "${v}")
      [[ ${sample26} == "${map}" ]]
      et "${v}" endpoint health >/dev/null
    done
    sleep 1
  done
  et 4 endpoint status -w json | python3 -c 'import json,sys;s=json.load(sys.stdin)[0]["Status"];assert s["leader"] and s["raftAppliedIndex"]>=int(sys.argv[1])' "${index}"
  leader=$(et 1 endpoint status -w json | python3 -c 'import json,sys;print(format(json.load(sys.stdin)[0]["Status"]["leader"],"x"))')
  if [[ ${leader} == "${old}" ]]; then et 1 move-leader "${replacement}"; fi
  sample25=$(members 0)
  [[ -n ${old} && ${sample25} == "${map}" ]]
  et 0 member remove "${old}"
  remaining=$(python3 -c 'import json,sys;m=json.loads(sys.argv[1]);del m["https://192.0.2.11:2380"];print(json.dumps(m,sort_keys=True))' "${map}")
  for v in 0 2 4; do
    sample24=$(members "${v}")
    [[ ${sample24} == "${remaining}" ]]
    et "${v}" endpoint health
  done
  kill -TERM -- "-${pid[1]}" 2>/dev/null || :
  wait "${pid[1]}" || :
  unset 'pid[1]'
  # Preserve the retired datastore on the same filesystem, never reset it or
  # feed it back into an active voter. Only after confirmed committed removal.
  retired="${d}/1/server/db/etcd-retired"
  [[ ! -e ${retired} && -d ${d}/1/server/db/etcd ]]
  mv "${d}/1/server/db/etcd" "${retired}"
  start 1 --disable-etcd --server="https://192.0.2.10:6443" --token-file="${d}/join1"
  ready 1
  sample23=$(k 1 get cm retained-api-canary -o jsonpath='{.metadata.uid}')
  [[ ${sample23} == "${retained_uid}" ]]
  k 1 create cm retained-api-write --from-literal=value=nonvoter
  sample22=$(k 4 get cm retained-api-write -o jsonpath='{.data.value}')
  sample21=$(members 0)
  [[ ${sample22} == nonvoter && ${sample21} == "${remaining}" && -d ${retired} ]]
  listeners=$(ns 1 ss -Hltn 'sport = :2380')
  [[ -z ${listeners} ]]
  echo 'Former voting API 1 serves authenticated reads/writes at same address with no peer listener or vote'
  echo 'Single committed removal: original 0/2 and promoted 4 member IDs verified on all remaining endpoints'
fi
ready 4
k 4 create cm before-loss --from-literal=value=original
# Agent uses a dedicated systemd cgroup: stopping it destroys the old tunnel,
# kubelet and containerd, while the registered identity remains on synthetic disk.
mkdir -p "${d}/agent/etc" "${d}/agent/kubelet"
agent() { systemd-run --collect --unit="${agent_unit}" -p KillMode=control-group -p Delegate=yes ip netns exec qg-vps-8 unshare -m bash "${d}/agent-start" "${d}/agent" agent --server="https://192.0.2.14:6443" --token-file="${d}/0/server/token" --node-name=fixture-agent --node-ip="192.0.2.18" --flannel-iface=qge8 --snapshotter=native --data-dir="${d}/agent/data"; }
node_uid() { k 4 get node fixture-agent -o jsonpath='{.metadata.uid}'; }
lease() { k 4 get lease -n kube-node-lease fixture-agent -o jsonpath='{.spec.renewTime}'; }
agent_ready() {
  for _ in {1..100}; do
    sample20=$(ip netns exec qg-vps-9 k3s kubectl --server=https://192.0.2.14:6443 --kubeconfig="${d}/k0" --request-timeout=4s get node fixture-agent -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) || sample20=
    sample19=$(ip netns exec qg-vps-9 k3s kubectl --server=https://192.0.2.14:6443 --kubeconfig="${d}/k0" --request-timeout=4s get lease -n kube-node-lease fixture-agent -o jsonpath='{.spec.renewTime}' 2>/dev/null) || sample19=
    if [[ ${sample20} == True ]] && [[ -n ${sample19} ]]; then return; fi
    sleep 1
  done
  echo 'Agent did not become Ready' >&2
  return 1
}
if [[ ${1:-} != --shift-vote ]]; then
  agent
  agent_ready
  uid=$(node_uid)
  oldpid=$(systemctl show "${agent_unit}" -p MainPID --value)
  [[ ${oldpid} -gt 1 && -n ${uid} ]]
  wg_fixture
fi
ip link set qgeb0 down
if [[ ${1:-} == --shift-vote ]]; then
  ip link set qgeb1 down
  if ip netns exec "qg-vps-9" ping -c1 -W1 "192.0.2.11" >/dev/null; then exit 1; fi
fi
if ip netns exec "qg-vps-9" ping -c1 -W1 "192.0.2.10" >/dev/null; then exit 1; fi
if [[ ${1:-} != --shift-vote ]]; then
  systemctl stop "${agent_unit}"
  [[ ! -e /proc/${oldpid} ]]
  ready 4
  baseline=$(lease)
  [[ -n ${baseline} ]]
  agent
  newpid=$(systemctl show "${agent_unit}" -p MainPID --value)
  [[ ${newpid} -gt 1 && ${newpid} != "${oldpid}" ]]
  for _ in {1..85}; do
    current=$(ip netns exec qg-vps-9 k3s kubectl --server=https://192.0.2.14:6443 --kubeconfig="${d}/k0" --request-timeout=4s get lease -n kube-node-lease fixture-agent -o jsonpath='{.spec.renewTime}' 2>/dev/null) || current=
    if [[ -n ${current} && ${current} != "${baseline}" ]]; then break; fi
    sleep 1
  done
  sample18=$(node_uid)
  [[ -n ${current} && ${current} != "${baseline}" && ${sample18} == "${uid}" ]]
  agent_ready
  ns 8 ss -Htn state established | grep -F "192.0.2.14:6443" >/dev/null
  echo 'New K3s agent PID, same Node UID, fresh Lease and established VPS API connection after HOME isolation'
else
  ready 4
  lease4() { k 4 get lease -n kube-node-lease fixture-4 -o jsonpath='{.spec.renewTime}'; }
  baseline=$(lease4)
  [[ -n ${baseline} ]]
  for _ in {1..45}; do
    next=$(lease4)
    [[ ${next} != "${baseline}" && -n ${next} ]] && break
    sleep 1
  done
  sample17=$(k 4 get node fixture-4 -o jsonpath='{.metadata.uid}')
  [[ ${next} != "${baseline}" && -n ${next} && ${sample17} == "${worker_uid}" ]]
fi
ready 4
sample16=$(k 4 get cm before-loss -o jsonpath='{.data.value}')
[[ ${sample16} == original ]]
k 4 create cm after-loss --from-literal=value=survived
sample15=$(k 4 get cm after-loss -o jsonpath='{.data.value}')
[[ ${sample15} == survived ]]
et 2 endpoint health
et 4 endpoint health
voters 4 3
ns 9 ping -c3 -W2 198.18.11.4 >/dev/null
for i in 2 4; do kill -0 "${pid[${i}]}"; done
echo 'Embedded target: three voters; HOME isolated; VPS API read/write, both surviving etcd endpoints and separate WG tunnel passed'

if [[ ${1:-} == --shift-vote ]]; then
  xray_probe
  sample14=$(k 4 get cm original-canary -o jsonpath='{.metadata.uid}')
  sample13=$(k 4 get cm promoted-canary -o jsonpath='{.data.value}')
  sample12=$(members 4)
  [[ ${sample14} == "${original_uid}" && ${sample13} == four-voters && ${sample12} == "${remaining}" ]]
  exit 0
fi
[[ $# == 1 ]] || exit 0
if [[ $1 == --restore-snapshot ]]; then
  # Restore from only snapshot + local synthetic server token, on an island
  # without a veth, route to any original member, agent, or production API.
  object_uid=$(k 4 get cm after-loss -o jsonpath='{.metadata.uid}')
  [[ -n ${object_uid} ]]
  ns 4 k3s etcd-snapshot save --data-dir="${d}/4" --node-name=fixture-4 --name=lab-recovery --snapshot-compress >"${d}/snapshot.log" 2>&1
  snaps=("${d}"/4/server/db/snapshots/lab-recovery-*)
  [[ ${#snaps[@]} == 1 && -s ${snaps[0]} ]]
  install -m0600 "${snaps[0]}" "${d}/restore.zip"
  install -m0600 "${d}/4/server/token" "${d}/restore-token"
  k 4 create cm after-snapshot --from-literal=value=source-only
  ip netns add qg-vps-6
  touch "${d}/restore-ns"
  ns 6 ip link set lo up
  ns 6 ip link add island type dummy
  ns 6 ip addr add "192.0.2.16/32" dev island
  ns 6 ip link set island up
  ns 6 ip route add default dev island
  mkdir -p "${d}/6/server"
  install -m0600 "${d}/restore-token" "${d}/6/server/token"
  start 6 --cluster-reset --cluster-reset-restore-path="${d}/restore.zip" --token-file="${d}/restore-token"
  for _ in {1..100}; do
    if ! kill -0 "${pid[6]}" 2>/dev/null; then break; fi
    sleep 1
  done
  ! kill -0 "${pid[6]}" 2>/dev/null || exit 1
  if ! wait "${pid[6]}"; then
    echo 'Isolated snapshot restore process failed; refusing to start restored API' >&2
    exit 1
  fi
  unset 'pid[6]'
  start 6 --token-file="${d}/restore-token"
  kr() { ns 6 k3s kubectl --server="https://192.0.2.16:6443" --kubeconfig="${d}/k0" --request-timeout=4s "$@"; }
  for _ in {1..70}; do
    sample11=$(ip netns exec qg-vps-6 k3s kubectl --server=https://192.0.2.16:6443 --kubeconfig="${d}/k0" --request-timeout=4s get --raw=/readyz 2>/dev/null) || sample11=
    if [[ ${sample11} == ok ]]; then break; fi
    sleep 1
  done
  voters 6 1
  et 6 endpoint health
  sample10=$(kr get cm after-loss -o jsonpath='{.metadata.uid}')
  sample9=$(kr get cm after-loss -o jsonpath='{.data.value}')
  [[ ${sample10} == "${object_uid}" && ${sample9} == survived ]]
  missing=$(kr get cm after-snapshot --ignore-not-found -o name)
  [[ -z ${missing} ]]
  kr create cm restored-write --from-literal=value=island
  sample8=$(kr get cm restored-write -o jsonpath='{.data.value}')
  [[ ${sample8} == island ]]
  voters 4 3
  missing=$(k 4 get cm restored-write --ignore-not-found -o name)
  sample7=$(k 4 get cm after-snapshot -o jsonpath='{.data.value}')
  [[ -z ${missing} && ${sample7} == source-only ]]
  echo 'Embedded K3s compressed snapshot restored to isolated single voter; original UID, snapshot boundary, separate writes and source membership verified'
  exit 0
fi
member_ids() { et "$1" member list -w json | python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert len(r)==3 and all(not x.get("isLearner") for x in r);print(sorted((x["name"],x["ID"],x["peerURLs"]) for x in r))'; }
diagnose() {
  local phase=$1 v peer alive api status
  echo "diagnostic phase=${phase}"
  for v in 0 2 4; do
    if ${supervised}; then systemctl show "${agent_unit}-s${v}" -p MainPID -p NRestarts -p ActiveState; fi
    alive=no
    kill -0 "${pid[${v}]}" 2>/dev/null && alive=yes
    status=$(ip netns exec "qg-vps-${v}" "${ctl}" --endpoints=https://127.0.0.1:2379 --cacert="${d}/${v}/server/tls/etcd/server-ca.crt" --cert="${d}/${v}/server/tls/etcd/client.crt" --key="${d}/${v}/server/tls/etcd/client.key" --command-timeout=4s endpoint status -w json 2>/dev/null | python3 -c 'import json,sys;s=json.load(sys.stdin)[0]["Status"];print("member=%s leader=%s term=%s applied=%s"%(s["header"]["member_id"],s.get("leader",0),s.get("raftTerm",0),s.get("raftAppliedIndex",0)))' 2>/dev/null) || status=unavailable
    api=unavailable
    if ip netns exec "qg-vps-${v}" k3s kubectl --server="https://192.0.2.$((v + 10)):6443" --kubeconfig="${d}/k0" --request-timeout=3s get --raw=/readyz >/dev/null 2>&1; then api=ready; fi
    echo "node=${v} alive=${alive} etcd=${status} local_api=${api}"
    for peer in 0 2 4; do
      [[ ${peer} == "${v}" ]] && continue
      if ip netns exec "qg-vps-${v}" ping -c1 -W1 "192.0.2.$((peer + 10))" >/dev/null; then echo "${v}->${peer} up"; else echo "${v}->${peer} down"; fi
    done
    # Only emit fixed signatures; server logs can contain credentials.
    for reason in 'leaderelection lost' 'leader election lost' 'context canceled' 'failed to validate server configuration' 'starting temporary etcd' 'stopping temporary etcd' 'failed to test datastore connection' 'level=fatal'; do
      if grep -Fqi "${reason}" "${d}/log${v}"; then echo "node=${v} log-signature=${reason}"; fi
    done
  done
}
members=$(member_ids 4)
object_uid=$(k 4 get cm after-loss -o jsonpath='{.metadata.uid}')
[[ -n ${object_uid} ]]
for i in 2 4; do
  if ${supervised}; then
    pid[${i}]=$(systemctl show "${agent_unit}-s${i}" -p MainPID --value)
    [[ ${pid[${i}]} -gt 1 ]]
  fi
  old=${pid[${i}]}
  db="${d}/${i}/server/db/etcd/member/snap/db"
  [[ -s ${db} ]]
  before=$(stat -c '%d:%i' "${db}")
  if ${supervised}; then systemctl stop "${agent_unit}-s${i}"; else
    kill -TERM -- "-${old}"
    wait "${old}" || :
  fi
  unset 'pid[$i]'
  [[ ! -e /proc/${old} ]]
  # HOME plus either VPS unavailable leaves only one vote. An independent
  # kernel tunnel is not a quorum or API health signal.
  survivor=$((6 - i))
  probe_status et "${survivor}" endpoint health >/dev/null 2>&1
  if ((probe_rc == 0)); then
    echo 'Unexpected quorum with one voter' >&2
    exit 1
  fi
  ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
  flags=()
  if [[ ${i} == 2 ]]; then flags+=(--disable-apiserver --disable-controller-manager --disable-scheduler); fi
  start "${i}" --server="https://192.0.2.10:6443" --token-file="${d}/join${i}" "${flags[@]}"
  [[ ${pid[${i}]} != "${old}" ]]
  probe_status ready 4
  if ((probe_rc != 0)); then
    diagnose partitioned-restart
    python3 - "${d}/log${i}" <<'PYLOG'
from pathlib import Path
import sys
s=Path(sys.argv[1]).read_text().lower()
for term in ('failed to get ca certs','cacerts','192.0.2.10:6443','bootstrap','datastore','deadline exceeded','connection refused','no route to host','i/o timeout','managed etcd cluster membership','etcdserver: no leader'):
 print(f'{term}: {s.count(term)}')
PYLOG
    # Change only the partition. Do not retry membership operations or change
    # tokens, peers, datastore files, the API endpoint or the starter PID.
    ip link set qgeb0 up
    probe_status ready 4
    if ((probe_rc != 0)); then
      diagnose home-reconnected
      exit 1
    fi
    diagnose home-ready
    for v in 0 2 4; do
      et "${v}" endpoint health
      sample6=$(member_ids "${v}")
      [[ ${sample6} == "${members}" ]]
    done
    sample5=$(stat -c '%d:%i' "${db}")
    [[ ${sample5} == "${before}" ]]
    kill -0 "${pid[${i}]}"
    k 4 create cm home-restored-control --from-literal=value=control
    echo "Negative result: HOME reconnection restored API writes and all three existing votes without another process restart" >&2
    exit 1
  fi
  for v in 2 4; do
    et "${v}" endpoint health
    sample4=$(member_ids "${v}")
    [[ ${sample4} == "${members}" ]]
  done
  after=$(stat -c '%d:%i' "${db}")
  echo "Restarted member ${i} backend file ${before} -> ${after}"
  # A backend file can be replaced during startup. Require unchanged etcd
  # membership/peer URLs above and original Kubernetes object UID plus data.
  sample3=$(k 4 get cm after-loss -o jsonpath='{.metadata.uid}')
  sample2=$(k 4 get cm after-loss -o jsonpath='{.data.value}')
  [[ ${sample3} == "${object_uid}" && ${sample2} == survived ]]
  k 4 create cm "restarted-${i}" --from-literal=value=recovered
  sample1=$(k 4 get cm "restarted-${i}" -o jsonpath='{.data.value}')
  [[ ${sample1} == recovered ]]
  echo "Restarted initialized voter ${i} with HOME still isolated: IDs unchanged; quorum and external API write recovered"
done
