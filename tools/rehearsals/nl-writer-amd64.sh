#!/bin/bash
# Dedicated empty VM; never use a real kubeconfig, host network, DB or credentials.
set -euo pipefail
observed0=$(hostname); observed1=$(uname -m); [[ ${observed0} == lima-nl-writer-amd64 && ${observed1} == x86_64 && ${EUID} == 0 ]]
d=/var/tmp/nl-writer-test; export KUBECONFIG="${d}/k"; k(){ k3s kubectl --request-timeout=15s "$@"; }
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
pid=$(systemctl show writer-voter -p MainPID --value); [[ ${pid} -gt 1 && -x ${d}/gate && ! -e ${d}/db/x-ui.db ]]
k create ns writer-lab
k3s ctr images pull "${img}" >"${d}/pull.log" 2>&1
mkdir "${d}/root"; k3s ctr images mount --rw "${img}" "${d}/root" >/dev/null
cat <<YAML | k apply -f -
apiVersion: apps/v1
kind: Deployment
metadata: {name: primary, namespace: writer-lab}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector: {matchLabels: {app: primary}}
  template:
    metadata: {labels: {app: primary}}
    spec:
      automountServiceAccountToken: false
      containers:
      - name: primary
        image: ${img}
        command: [/writer-gate, cluster]
        volumeMounts: [{name: gate, mountPath: /writer-gate, readOnly: true}, {name: interlock, mountPath: /run/vpn-owner/writer.lock, readOnly: true}, {name: database, mountPath: /etc/x-ui}]
      volumes: [{name: gate, hostPath: {path: ${d}/gate, type: File}}, {name: interlock, hostPath: {path: ${d}/lock, type: File}}, {name: database, hostPath: {path: ${d}/db, type: Directory}}]
YAML
holder(){ local proc f db lock; for proc in /proc/[0-9]*;do observed0=$(cat "${proc}/comm" 2>/dev/null) || continue; [[ ${observed0} == x-ui ]] || continue; db=0; lock=0; for f in "${proc}"/fd/*;do [[ ${f} -ef ${d}/lock ]] && lock=1; [[ ${f} -ef ${d}/db/x-ui.db ]] && db=1; done; if ((db && lock)); then echo "${proc##*/}";fi;done; }
await_owner(){ local p; for _ in {1..100};do p=$(holder); if [[ ${p} =~ ^[0-9]+$ ]] && grep -q "$1" "/proc/${p}/cgroup";then return 0;fi;sleep 1;done;return 1; }
native(){ systemd-run --collect --unit="$1" -p "RootDirectory=${d}/root" -p MountAPIVFS=yes -p PrivateNetwork=yes -p WorkingDirectory=/app -p "BindPaths=${d}/db:/etc/x-ui" -p "BindReadOnlyPaths=${d}/gate:/writer-gate ${d}/lock:/run/vpn-owner/writer.lock" /writer-gate native; }
await_owner kubepods; native writer-should-deny; sleep 2; journalctl -u writer-should-deny --no-pager |grep -q 'writer interlock not acquired'; await_owner kubepods
k -n writer-lab rollout restart deployment/primary; k -n writer-lab rollout status deployment/primary --timeout=120s; await_owner kubepods
k -n writer-lab scale deployment/primary --replicas=0; k -n writer-lab wait --for=delete pod -l app=primary --timeout=120s; native writer-systemd; await_owner writer-systemd
k -n writer-lab scale deployment/primary --replicas=1
for _ in {1..80};do if k3s kubectl --request-timeout=15s -n writer-lab logs deployment/primary 2>/dev/null|grep -q 'writer interlock not acquired';then break;fi;sleep 1;done
k -n writer-lab logs deployment/primary|grep -q 'writer interlock not acquired'; await_owner writer-systemd; k -n writer-lab create cm voter-write --from-literal=value=native-active
systemctl stop writer-systemd; await_owner kubepods; observed0=$(k -n writer-lab get cm voter-write -o jsonpath='{.data.value}'); observed1=$(systemctl show writer-voter -p MainPID --value); [[ ${observed0} == native-active && ${observed1} == "${pid}" ]]; k get --raw=/readyz; echo ' amd64: competing starts denied both ways, rollout and readmission verified'
