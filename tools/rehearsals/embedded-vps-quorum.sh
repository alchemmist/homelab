#!/bin/bash
# Fresh isolated target topology, not a production migration or restore command.
set -euo pipefail
[[ $(hostname) == lima-ingress-cni-evening && ${EUID} == 0 ]] || exit 2
[[ $# == 0 || ( $# == 1 && ( $1 == --restart-voters || $1 == --supervised-restart || $1 == --restore-snapshot || $1 == --shift-vote ) ) ]] || exit 2
supervised=false;[[ ${1:-} != --supervised-restart ]] || supervised=true
nodes=(0 2 4 8 9);joins=(2 4)
if [[ ${1:-} == --shift-vote ]];then nodes+=(1);joins=(1 2 4);fi
umask 077
d=$(mktemp -d /var/tmp/embedded-vps.XXXXXXXX);declare -A pid
bridge=qg-vps-lab
ip link add "$bridge" type bridge
agent_unit="qg-agent-${d##*.}"
cleanup(){ if [[ -d $d/role4 ]];then unset 'pid[4]';fi;systemctl stop "${agent_unit}-promote" >/dev/null 2>&1 || :;if $supervised;then for i in 0 2 4;do systemctl stop "${agent_unit}-s$i" >/dev/null 2>&1 || :;unset 'pid[$i]';done;fi;systemctl stop "${agent_unit}" >/dev/null 2>&1 || :;for i in 6 4 2 1 0;do if [[ -v pid[$i] ]];then kill -- "-${pid[$i]}" 2>/dev/null || :;fi;done;for i in 6 4 2 1 0;do if [[ -v pid[$i] ]];then wait "${pid[$i]}" || :;fi;done;for i in "${nodes[@]}";do ip link del "qgeb$i" 2>/dev/null || :;ip netns del "qg-vps-$i" || :;done;if [[ ${1:-} == --restore-snapshot || -e "$d/restore-ns" ]];then ip netns del qg-vps-6 || :;fi;ip link del "$bridge";rm -rf -- "$d"; }
trap cleanup EXIT
ip link set "$bridge" up
ns(){ local i=$1;shift;ip netns exec "qg-vps-$i" "$@"; }
addr(){ echo "192.0.2.$(($1+10))"; }
for i in "${nodes[@]}";do
 ip netns add "qg-vps-$i";ip link add "qgeb$i" type veth peer name "qge$i";ip link set "qge$i" netns "qg-vps-$i";ip link set "qgeb$i" master "$bridge";ip link set "qgeb$i" up
 ns "$i" ip link set lo up;ns "$i" ip link set "qge$i" up;ns "$i" ip addr add "$(addr "$i")/24" dev "qge$i";ns "$i" ip route add default dev "qge$i"
done
ctl=$(find /var/tmp/etcd-tools.* -name etcdctl -type f |head -1);[[ -x $ctl ]]
cat >"$d/ns-start" <<'SHNS'
set -eu
mount --make-rprivate /
mount -t tmpfs tmpfs /run
for p in /etc/rancher /var/lib/rancher;do mkdir -p "$p";mount -t tmpfs tmpfs "$p";done
exec k3s server "$@"
SHNS
start(){ local i=$1;shift;mkdir -p "$d/$i";local cmd=(ip netns exec "qg-vps-$i" unshare -m bash "$d/ns-start" --disable-agent --node-name="fixture-$i" --node-ip="$(addr "$i")" --advertise-address="$(addr "$i")" --tls-san="$(addr "$i")" --data-dir="$d/$i" --write-kubeconfig="$d/k$i" "--disable=traefik,servicelb,metrics-server,coredns,local-storage" "$@")
 if $supervised;then systemd-run --collect --unit="${agent_unit}-s$i" -p Restart=always -p RestartSec=5 -p StartLimitIntervalSec=10 -p StartLimitBurst=5 -p KillMode=process -p TimeoutStartSec=infinity -p TimeoutStopSec=90 -p "StandardOutput=append:$d/log$i" -p "StandardError=append:$d/log$i" "${cmd[@]}";pid[$i]=$(systemctl show "${agent_unit}-s$i" -p MainPID --value);[[ ${pid[$i]} -gt 1 ]];else setsid "${cmd[@]}" >"$d/log$i" 2>&1 & pid[$i]=$!;fi; }
k(){ local i=$1;shift;ns 9 k3s kubectl --server="https://$(addr "$i"):6443" --kubeconfig="$d/k0" --request-timeout=4s "$@"; }
et(){ local i=$1;shift;local cert="$d/$i/server/tls/etcd";ns "$i" "$ctl" --endpoints=https://127.0.0.1:2379 --cacert="$cert/server-ca.crt" --cert="$cert/client.crt" --key="$cert/client.key" --command-timeout=4s "$@"; }
ready(){ local i=$1; for _ in {1..70};do if [[ $(k "$i" get --raw=/readyz 2>/dev/null) == ok ]];then return;fi;sleep 1;done;echo "API $i not ready" >&2;return 1; }
voters(){ et "$1" member list -w json|python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert len(r)==int(sys.argv[1]) and all(not x.get("isLearner") and x["name"] for x in r)' "$2"; }
members(){ et "$1" member list -w json|python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert all(len(x["peerURLs"])==1 and not x.get("isLearner") and x["name"] for x in r);print(json.dumps({x["peerURLs"][0]:format(x["ID"],"x") for x in r},sort_keys=True))'; }
cat >"$d/agent-start" <<'AGENT'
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
wg_fixture(){
 local i
for i in 4 9;do wg genkey >"$d/key$i";wg pubkey <"$d/key$i" >"$d/pub$i";ns "$i" ip link add testwg type wireguard;ns "$i" ip addr add "198.18.11.$i/24" dev testwg;ns "$i" wg set testwg private-key "$d/key$i" listen-port 32085;ns "$i" ip link set testwg up;done
ns 4 wg set testwg peer "$(cat "$d/pub9")" allowed-ips 198.18.11.9/32;ns 9 wg set testwg peer "$(cat "$d/pub4")" endpoint "$(addr 4):32085" allowed-ips 198.18.11.4/32
ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
}
start 0 --cluster-init;ready 0
count=1
for i in "${joins[@]}";do count=$((count+1));flags=();if [[ $i == 2 ]];then flags+=(--disable-apiserver --disable-controller-manager --disable-scheduler);fi
 if [[ ${1:-} == --shift-vote && $i == 4 ]];then
  ready 1;k 1 create cm retained-api-canary --from-literal=value=before-demotion;retained_uid=$(k 1 get cm retained-api-canary -o jsonpath='{.metadata.uid}');[[ -n $retained_uid ]]
  voters 0 3;original=$(members 0);k 0 create cm original-canary --from-literal=value=three-voters;original_uid=$(k 0 get cm original-canary -o jsonpath='{.metadata.uid}');[[ -n $original_uid ]]
  ns 0 k3s etcd-snapshot save --data-dir="$d/0" --node-name=fixture-0 --name=before-shift --snapshot-compress >"$d/snapshot.log" 2>&1
  snaps=("$d"/0/server/db/snapshots/before-shift-*);[[ ${#snaps[@]} == 1 && -s ${snaps[0]} ]]
 fi
 install -m0600 "$d/0/server/token" "$d/join$i"
 if [[ ${1:-} == --shift-vote && $i == 4 ]];then
  mkdir -p "$d/role4/etc" "$d/role4/kubelet";wg_fixture
  role4(){ local role=$1;shift;systemd-run --collect --unit="${agent_unit}-promote" -p Delegate=yes -p KillMode=control-group ip netns exec qg-vps-4 unshare -m bash "$d/agent-start" "$d/role4" "$role" --server="https://$(addr 0):6443" --token-file="$d/join4" --node-name=fixture-4 --node-ip="$(addr 4)" --flannel-iface=qge4 --snapshotter=native --data-dir="$d/4" "$@"; }
  role4 agent
  for _ in {1..75};do if [[ $(k 0 get node fixture-4 -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) == True ]];then break;fi;sleep 1;done
  k 0 wait --for=condition=Ready node/fixture-4 --timeout=10s
  worker_uid=$(k 0 get node fixture-4 -o jsonpath='{.metadata.uid}');[[ -n $worker_uid && -s $d/role4/etc/node/password && ! -d $d/4/server/db/etcd ]]
  worker_pass=$(sha256sum "$d/role4/etc/node/password");worker_pid=$(systemctl show "${agent_unit}-promote" -p MainPID --value);[[ $worker_pid -gt 1 ]]
  ns 9 ping -c1 -W2 198.18.11.4 >/dev/null;systemctl stop "${agent_unit}-promote";[[ ! -e /proc/$worker_pid ]];ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
  role4 server --advertise-address="$(addr 4)" --tls-san="$(addr 4)" --write-kubeconfig="$d/k4" --disable=traefik,servicelb,metrics-server,coredns,local-storage
  pid[4]=$(systemctl show "${agent_unit}-promote" -p MainPID --value);[[ ${pid[4]} -gt 1 && ${pid[4]} != "$worker_pid" ]]
 else
 start "$i" --server="https://$(addr 0):6443" --token-file="$d/join$i" "${flags[@]}"
 fi
 for _ in {1..75};do if voters 0 "$count" >/dev/null 2>&1;then break;fi;sleep 1;done;voters 0 "$count";# Membership on 0 can precede the joining server exposing its own TLS
 # client listener. Wait for local read readiness before the health window.
 for _ in {1..45};do if et "$i" endpoint status >/dev/null 2>&1;then break;fi;sleep 1;done
 for _ in {1..3};do et "$i" endpoint health;sleep 1;done;done
if [[ ${1:-} == --shift-vote ]];then
 # Lab member IDs come only from the isolated TLS-authenticated etcd. Do
 # not generalize this fixture into a production membership command.
 ready 4;[[ $(k 4 get node fixture-4 -o jsonpath='{.metadata.uid}') == "$worker_uid" && $(sha256sum "$d/role4/etc/node/password") == "$worker_pass" ]];k 4 wait --for=condition=Ready node/fixture-4 --timeout=45s
 for _ in {1..45};do if [[ $(k 4 get node fixture-4 -o 'jsonpath={.metadata.labels.node-role\.kubernetes\.io/etcd}') == true ]];then break;fi;sleep 1;done
 [[ $(k 4 get node fixture-4 -o 'jsonpath={.metadata.labels.node-role\.kubernetes\.io/etcd}') == true ]];ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
 echo 'Former worker now Ready voter/API: same Node UID/password, changed K3s PID, separate WG still serving'
 ready 4;k 4 create cm promoted-canary --from-literal=value=four-voters

 map=$(members 0);python3 -c 'import json,sys;a,b=map(json.loads,sys.argv[1:]);assert len(a)==3 and a.items()<=b.items() and set(b)-set(a)=={"https://192.0.2.14:2380"}' "$original" "$map"
 read -r old replacement <<<"$(python3 -c 'import sys,json;m=json.loads(sys.argv[1]);assert set(m)=={"https://192.0.2.%d:2380"%n for n in (10,11,12,14)} and len(set(m.values()))==4;print(m["https://192.0.2.11:2380"],m["https://192.0.2.10:2380"])' "$map")"
 # Require member 4 to have applied at least a post-promotion commit, not
 # merely to be listed. Keep all four live throughout this preflight.
 index=$(et 0 endpoint status -w json|python3 -c 'import json,sys;print(json.load(sys.stdin)[0]["Status"]["raftAppliedIndex"])')
 for _ in {1..5};do for v in 0 1 2 4;do [[ $(members "$v") == "$map" ]];et "$v" endpoint health >/dev/null;done;sleep 1;done
 et 4 endpoint status -w json|python3 -c 'import json,sys;s=json.load(sys.stdin)[0]["Status"];assert s["leader"] and s["raftAppliedIndex"]>=int(sys.argv[1])' "$index"
 leader=$(et 1 endpoint status -w json|python3 -c 'import json,sys;print(format(json.load(sys.stdin)[0]["Status"]["leader"],"x"))');if [[ $leader == "$old" ]];then et 1 move-leader "$replacement";fi
 [[ -n $old && $(members 0) == "$map" ]];et 0 member remove "$old";remaining=$(python3 -c 'import json,sys;m=json.loads(sys.argv[1]);del m["https://192.0.2.11:2380"];print(json.dumps(m,sort_keys=True))' "$map")
 for v in 0 2 4;do [[ $(members "$v") == "$remaining" ]];et "$v" endpoint health;done
 kill -TERM -- "-${pid[1]}" 2>/dev/null || :;wait "${pid[1]}" || :;unset 'pid[1]'
 # Preserve the retired datastore on the same filesystem, never reset it or
 # feed it back into an active voter. Only after confirmed committed removal.
 retired="$d/1/server/db/etcd-retired";[[ ! -e $retired && -d $d/1/server/db/etcd ]];mv "$d/1/server/db/etcd" "$retired"
 start 1 --disable-etcd --server="https://$(addr 0):6443" --token-file="$d/join1";ready 1
 [[ $(k 1 get cm retained-api-canary -o jsonpath='{.metadata.uid}') == "$retained_uid" ]]
 k 1 create cm retained-api-write --from-literal=value=nonvoter
 [[ $(k 4 get cm retained-api-write -o jsonpath='{.data.value}') == nonvoter && $(members 0) == "$remaining" && -d $retired ]]
 listeners=$(ns 1 ss -Hltn 'sport = :2380');[[ -z $listeners ]]
 echo 'Former voting API 1 serves authenticated reads/writes at same address with no peer listener or vote'
 echo 'Single committed removal: original 0/2 and promoted 4 member IDs verified on all remaining endpoints'
fi
ready 4;k 4 create cm before-loss --from-literal=value=original
# Agent uses a dedicated systemd cgroup: stopping it destroys the old tunnel,
# kubelet and containerd, while the registered identity remains on synthetic disk.
mkdir -p "$d/agent/etc" "$d/agent/kubelet"
agent(){ systemd-run --collect --unit="$agent_unit" -p KillMode=control-group -p Delegate=yes ip netns exec qg-vps-8 unshare -m bash "$d/agent-start" "$d/agent" agent --server="https://$(addr 4):6443" --token-file="$d/0/server/token" --node-name=fixture-agent --node-ip="$(addr 8)" --flannel-iface=qge8 --snapshotter=native --data-dir="$d/agent/data"; }
node_uid(){ k 4 get node fixture-agent -o jsonpath='{.metadata.uid}'; }
lease(){ k 4 get lease -n kube-node-lease fixture-agent -o jsonpath='{.spec.renewTime}'; }
agent_ready(){ for _ in {1..100};do if [[ $(k 4 get node fixture-agent -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) == True ]] && [[ -n $(lease 2>/dev/null) ]];then return;fi;sleep 1;done;echo 'Agent did not become Ready' >&2;return 1; }
if [[ ${1:-} != --shift-vote ]];then
agent;agent_ready;uid=$(node_uid);oldpid=$(systemctl show "$agent_unit" -p MainPID --value);[[ $oldpid -gt 1 && -n $uid ]]
wg_fixture
fi
ip link set qgeb0 down
if [[ ${1:-} == --shift-vote ]];then ip link set qgeb1 down;if ns 9 ping -c1 -W1 "$(addr 1)" >/dev/null;then exit 1;fi;fi
if ns 9 ping -c1 -W1 "$(addr 0)" >/dev/null;then exit 1;fi
if [[ ${1:-} != --shift-vote ]];then
systemctl stop "$agent_unit";[[ ! -e /proc/$oldpid ]];ready 4;baseline=$(lease);[[ -n $baseline ]]
agent;newpid=$(systemctl show "$agent_unit" -p MainPID --value);[[ $newpid -gt 1 && $newpid != "$oldpid" ]]
for _ in {1..85};do current=$(lease 2>/dev/null || :);if [[ -n $current && $current != "$baseline" ]];then break;fi;sleep 1;done
[[ -n $current && $current != "$baseline" && $(node_uid) == "$uid" ]];agent_ready
ns 8 ss -Htn state established | grep -F "$(addr 4):6443" >/dev/null
echo 'New K3s agent PID, same Node UID, fresh Lease and established VPS API connection after HOME isolation'
else
 ready 4;lease4(){ k 4 get lease -n kube-node-lease fixture-4 -o jsonpath='{.spec.renewTime}'; };baseline=$(lease4);[[ -n $baseline ]];for _ in {1..45};do next=$(lease4);[[ $next != "$baseline" && -n $next ]] && break;sleep 1;done;[[ $next != "$baseline" && -n $next && $(k 4 get node fixture-4 -o jsonpath='{.metadata.uid}') == "$worker_uid" ]]
fi
ready 4;[[ $(k 4 get cm before-loss -o jsonpath='{.data.value}') == original ]];k 4 create cm after-loss --from-literal=value=survived
[[ $(k 4 get cm after-loss -o jsonpath='{.data.value}') == survived ]];et 2 endpoint health;et 4 endpoint health;voters 4 3
ns 9 ping -c3 -W2 198.18.11.4 >/dev/null;for i in 2 4;do kill -0 "${pid[$i]}";done
echo 'Embedded target: three voters; HOME isolated; VPS API read/write, both surviving etcd endpoints and separate WG tunnel passed'

if [[ ${1:-} == --shift-vote ]];then [[ $(k 4 get cm original-canary -o jsonpath='{.metadata.uid}') == "$original_uid" && $(k 4 get cm promoted-canary -o jsonpath='{.data.value}') == four-voters && $(members 4) == "$remaining" ]];exit 0;fi
[[ $# == 1 ]] || exit 0
if [[ $1 == --restore-snapshot ]];then
 # Restore from only snapshot + local synthetic server token, on an island
 # without a veth, route to any original member, agent, or production API.
 object_uid=$(k 4 get cm after-loss -o jsonpath='{.metadata.uid}');[[ -n $object_uid ]]
 ns 4 k3s etcd-snapshot save --data-dir="$d/4" --node-name=fixture-4 --name=lab-recovery --snapshot-compress >"$d/snapshot.log" 2>&1
 snaps=("$d"/4/server/db/snapshots/lab-recovery-*);[[ ${#snaps[@]} == 1 && -s ${snaps[0]} ]];install -m0600 "${snaps[0]}" "$d/restore.zip";install -m0600 "$d/4/server/token" "$d/restore-token"
 k 4 create cm after-snapshot --from-literal=value=source-only
 ip netns add qg-vps-6;touch "$d/restore-ns";ns 6 ip link set lo up;ns 6 ip link add island type dummy;ns 6 ip addr add "$(addr 6)/32" dev island;ns 6 ip link set island up;ns 6 ip route add default dev island
 mkdir -p "$d/6/server";install -m0600 "$d/restore-token" "$d/6/server/token";start 6 --cluster-reset --cluster-reset-restore-path="$d/restore.zip" --token-file="$d/restore-token"
 for _ in {1..100};do if ! kill -0 "${pid[6]}" 2>/dev/null;then break;fi;sleep 1;done
 ! kill -0 "${pid[6]}" 2>/dev/null || exit 1;if ! wait "${pid[6]}";then
  echo 'Isolated snapshot restore process failed; refusing to start restored API' >&2
  exit 1
 fi;unset 'pid[6]'
 start 6 --token-file="$d/restore-token"
 kr(){ ns 6 k3s kubectl --server="https://$(addr 6):6443" --kubeconfig="$d/k0" --request-timeout=4s "$@"; }
 for _ in {1..70};do if [[ $(kr get --raw=/readyz 2>/dev/null) == ok ]];then break;fi;sleep 1;done
 voters 6 1;et 6 endpoint health;[[ $(kr get cm after-loss -o jsonpath='{.metadata.uid}') == "$object_uid" && $(kr get cm after-loss -o jsonpath='{.data.value}') == survived ]]
 missing=$(kr get cm after-snapshot --ignore-not-found -o name);[[ -z $missing ]];kr create cm restored-write --from-literal=value=island;[[ $(kr get cm restored-write -o jsonpath='{.data.value}') == island ]]
 voters 4 3;missing=$(k 4 get cm restored-write --ignore-not-found -o name);[[ -z $missing && $(k 4 get cm after-snapshot -o jsonpath='{.data.value}') == source-only ]]
 echo 'Embedded K3s compressed snapshot restored to isolated single voter; original UID, snapshot boundary, separate writes and source membership verified';exit 0
fi
member_ids(){ et "$1" member list -w json | python3 -c 'import json,sys;r=json.load(sys.stdin)["members"];assert len(r)==3 and all(not x.get("isLearner") for x in r);print(sorted((x["name"],x["ID"],x["peerURLs"]) for x in r))'; }
diagnose(){ local phase=$1 v peer alive api status
 echo "diagnostic phase=$phase"
 for v in 0 2 4;do
  if $supervised;then systemctl show "${agent_unit}-s$v" -p MainPID -p NRestarts -p ActiveState;fi
  alive=no;kill -0 "${pid[$v]}" 2>/dev/null && alive=yes
  status=$(et "$v" endpoint status -w json 2>/dev/null | python3 -c 'import json,sys;s=json.load(sys.stdin)[0]["Status"];print("member=%s leader=%s term=%s applied=%s"%(s["header"]["member_id"],s.get("leader",0),s.get("raftTerm",0),s.get("raftAppliedIndex",0)))' 2>/dev/null) || status=unavailable
  api=unavailable;if ns "$v" k3s kubectl --server="https://$(addr "$v"):6443" --kubeconfig="$d/k0" --request-timeout=3s get --raw=/readyz > /dev/null 2>&1;then api=ready;fi
  echo "node=$v alive=$alive etcd=$status local_api=$api"
  for peer in 0 2 4;do [[ $peer == "$v" ]] && continue;if ns "$v" ping -c1 -W1 "$(addr "$peer")" >/dev/null;then echo "$v->$peer up";else echo "$v->$peer down";fi;done
  # Only emit fixed signatures; server logs can contain credentials.
  for reason in 'leaderelection lost' 'leader election lost' 'context canceled' 'failed to validate server configuration' 'starting temporary etcd' 'stopping temporary etcd' 'failed to test datastore connection' 'level=fatal';do
   if grep -Fqi "$reason" "$d/log$v";then echo "node=$v log-signature=$reason";fi
  done
 done
}
members=$(member_ids 4);object_uid=$(k 4 get cm after-loss -o jsonpath='{.metadata.uid}');[[ -n $object_uid ]]
for i in 2 4;do
 if $supervised;then pid[$i]=$(systemctl show "${agent_unit}-s$i" -p MainPID --value);[[ ${pid[$i]} -gt 1 ]];fi
 old=${pid[$i]};db="$d/$i/server/db/etcd/member/snap/db";[[ -s $db ]];before=$(stat -c '%d:%i' "$db")
 if $supervised;then systemctl stop "${agent_unit}-s$i";else kill -TERM -- "-$old";wait "$old" || :;fi;unset 'pid[$i]';[[ ! -e /proc/$old ]]
 # HOME plus either VPS unavailable leaves only one vote. An independent
 # kernel tunnel is not a quorum or API health signal.
 survivor=$((6-i));if et "$survivor" endpoint health >/dev/null 2>&1;then echo 'Unexpected quorum with one voter' >&2;exit 1;fi
 ns 9 ping -c1 -W2 198.18.11.4 >/dev/null
 flags=();if [[ $i == 2 ]];then flags+=(--disable-apiserver --disable-controller-manager --disable-scheduler);fi
 start "$i" --server="https://$(addr 0):6443" --token-file="$d/join$i" "${flags[@]}"
 [[ ${pid[$i]} != "$old" ]];if ! ready 4;then
  diagnose partitioned-restart
  python3 - "$d/log$i" <<'PYLOG'
from pathlib import Path
import sys
s=Path(sys.argv[1]).read_text().lower()
for term in ('failed to get ca certs','cacerts','192.0.2.10:6443','bootstrap','datastore','deadline exceeded','connection refused','no route to host','i/o timeout','managed etcd cluster membership','etcdserver: no leader'):
 print(f'{term}: {s.count(term)}')
PYLOG
  # Change only the partition. Do not retry membership operations or change
  # tokens, peers, datastore files, the API endpoint or the starter PID.
  ip link set qgeb0 up;if ! ready 4;then diagnose home-reconnected;exit 1;fi;diagnose home-ready;for v in 0 2 4;do et "$v" endpoint health;[[ $(member_ids "$v") == "$members" ]];done
  [[ $(stat -c '%d:%i' "$db") == "$before" ]];kill -0 "${pid[$i]}"
  k 4 create cm home-restored-control --from-literal=value=control
  echo "Negative result: HOME reconnection restored API writes and all three existing votes without another process restart" >&2
  exit 1
 fi
 for v in 2 4;do et "$v" endpoint health;[[ $(member_ids "$v") == "$members" ]];done
 after=$(stat -c '%d:%i' "$db");echo "Restarted member $i backend file $before -> $after"
 # A backend file can be replaced during startup. Require unchanged etcd
 # membership/peer URLs above and original Kubernetes object UID plus data.
 [[ $(k 4 get cm after-loss -o jsonpath='{.metadata.uid}') == "$object_uid" && $(k 4 get cm after-loss -o jsonpath='{.data.value}') == survived ]]
 k 4 create cm "restarted-$i" --from-literal=value=recovered;[[ $(k 4 get cm "restarted-$i" -o jsonpath='{.data.value}') == recovered ]]
 echo "Restarted initialized voter $i with HOME still isolated: IDs unchanged; quorum and external API write recovered"
done
