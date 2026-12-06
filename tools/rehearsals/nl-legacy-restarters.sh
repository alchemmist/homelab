#!/bin/bash
# Disposable embedded voter. Synthetic DB, namespace-only admission, fixture units only.
set -euo pipefail
sample14=$(hostname)
[[ ${sample14} == lima-ingress-cni-evening && ${EUID} == 0 ]] || exit 2
[[ $# == 0 || ($# == 1 && $1 == --restart-voter) ]] || exit 2
if compgen -G '/run/nl-handback-*/transition.claim' >/dev/null; then
  echo 'Prior ambiguous fixture handback: inspect before a new cycle' >&2
  exit 1
fi
lab=/var/tmp/real-writer.snNve0nj
export KUBECONFIG="${lab}/k"
k=(k3s kubectl --request-timeout=12s)
n=("${k[@]}" -n nl-migration)
d=$(mktemp -d /var/tmp/nl-commission.XXXXXXXX)
mkdir "${d}/db" "${d}/root"
install -m0444 /dev/null "${d}/lock"
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
systemd-run --collect --unit=migration-voter -p KillMode=process -p Restart=always -p RestartSec=5 -p StartLimitIntervalSec=10 -p StartLimitBurst=5 k3s server --cluster-init --data-dir "${lab}/k3s" --write-kubeconfig "${KUBECONFIG}" --disable traefik --disable servicelb --disable metrics-server --disable coredns --disable local-storage
for _ in {1..60}; do
  "${k[@]}" get --raw=/readyz 2>/dev/null && break
  sleep 1
done
pid=$(systemctl show migration-voter -p MainPID --value)
[[ ${pid} -gt 1 ]]
"${k[@]}" create ns nl-migration
k3s ctr images mount --rw "${img}" "${d}/root" >/dev/null
unit=/run/systemd/system/nl-legacy-fixture.service
[[ ! -e ${unit} && ! -L ${unit} ]]
cat >"${unit}" <<EOF
[Service]
RootDirectory=${d}/root
PrivateNetwork=yes
MountAPIVFS=yes
WorkingDirectory=/app
BindPaths=${d}/db:/etc/x-ui
ExecStart=/app/x-ui
Restart=on-failure
EOF
systemctl daemon-reload
cat <<EOF | "${k[@]}" create -f -
apiVersion: apps/v1
kind: Deployment
metadata: {name: primary, namespace: nl-migration}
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
        command: [/app/DockerEntrypoint.sh]
        volumeMounts: [{name: database, mountPath: /etc/x-ui}, {name: gate, mountPath: /writer-gate, readOnly: true}, {name: lock, mountPath: /run/vpn-owner/writer.lock, readOnly: true}]
      volumes: [{name: database, hostPath: {path: ${d}/db, type: Directory}}, {name: gate, hostPath: {path: ${lab}/gate, type: File}}, {name: lock, hostPath: {path: ${d}/lock, type: File}}]
EOF
writer() {
  python3 - "${d}" <<'PY'
import pathlib,sys,os
base=pathlib.Path(sys.argv[1]); db=base/'db/x-ui.db'; lock=base/'lock'
for p in pathlib.Path('/proc').glob('[0-9]*'):
 try:
  if (p/'comm').read_text().strip()!='x-ui':continue
  fds={(s.st_dev,s.st_ino) for f in (p/'fd').iterdir() for s in [f.stat()]};key=lambda f:(f.stat().st_dev,f.stat().st_ino)
  if key(db) in fds:print(p.name, 'gated' if key(lock) in fds else 'legacy')
 except (FileNotFoundError,PermissionError):continue
PY
}
await_writer() {
  for _ in {1..60}; do
    sample13=$(writer)
    [[ ${sample13} =~ ^[0-9]+\ $1$ ]] && return
    sleep 1
  done
  return 1
}
await_writer legacy
old_uid=$("${n[@]}" get pod -l app=primary -o jsonpath='{.items[0].metadata.uid}')
lock_pin=$(stat -c '%d:%i:%u:%a:%h' "${d}/lock")
flock -n "${d}/lock" true
# Actual systemd start must be impossible, not just disabled at boot.
mv "${unit}" "${d}/old.service"
ln -s /dev/null "${unit}"
systemctl daemon-reload
if systemctl start nl-legacy-fixture; then exit 1; fi
sample12=$(systemctl show nl-legacy-fixture -p LoadState --value)
[[ ${sample12} == masked ]]
cat <<'EOF' | "${k[@]}" apply -f -
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: {name: nl-migration-freeze}
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules: [{apiGroups: [''], apiVersions: [v1], operations: [CREATE], resources: [pods]}]
  validations: [{expression: 'false', message: 'nl-migration-pod-freeze'}]
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: {name: nl-migration-freeze}
spec:
  policyName: nl-migration-freeze
  validationActions: [Deny]
  matchResources:
    namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: nl-migration}}
EOF
for _ in {1..30}; do
  "${n[@]}" run fence-test --image="${img}" --restart=Never --dry-run=server 2>"${d}/deny" >/dev/null || grep -q nl-migration-pod-freeze "${d}/deny" && { grep -q nl-migration-pod-freeze "${d}/deny" && break; }
  sleep 1
done
grep -q nl-migration-pod-freeze "${d}/deny"
"${n[@]}" scale deploy/primary --replicas=0
"${n[@]}" wait --for=delete pod -l app=primary --timeout=90s
"${n[@]}" scale deploy/primary --replicas=1
for _ in {1..30}; do
  "${n[@]}" get events --field-selector reason=FailedCreate -o json | grep -q nl-migration-pod-freeze && break
  sleep 1
done
"${n[@]}" get events --field-selector reason=FailedCreate -o json | grep -q nl-migration-pod-freeze
sample11=$("${n[@]}" get pods -o name)
sample10=$(writer)
[[ -z ${sample11} && -z ${sample10} ]]
python3 -I - "${d}/db/x-ui.db" <<'PY'
import runpy,sys
runpy.run_path('/run/writer-controller.py')['Watchdog']({'databases':[sys.argv[1]]}).verify_database_idle()
PY
"${n[@]}" scale deploy/primary --replicas=0
"${n[@]}" patch deploy primary --type=json -p='[{"op":"replace","path":"/spec/template/spec/containers/0/command","value":["/writer-gate","cluster"]}]'
# Start real gated native while both legacy restarters remain denied.
systemd-run --collect --unit=nl-commission-native -p RootDirectoryStartOnly=yes -p "ExecStartPre=+/usr/bin/python3 -I /run/nl-fixture-prestart.py ${d} ${old_uid} ${lock_pin} ${img}" -p "RootDirectory=${d}/root" -p PrivateNetwork=yes -p MountAPIVFS=yes -p WorkingDirectory=/app -p "BindPaths=${d}/db:/etc/x-ui" -p "BindReadOnlyPaths=${lab}/gate:/writer-gate ${d}/lock:/run/vpn-owner/writer.lock" /writer-gate native
await_writer gated
! flock -n "${d}/lock" true || exit 1
"${n[@]}" create cm migration-write --from-literal=value=native-active
# Independently owned fixture policy: reverting the Deployment cannot remove it.
"${k[@]}" create ns nl-policy-control
cat <<EOF | "${k[@]}" apply -f -
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: {name: nl-migration-gated}
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules: [{apiGroups: [''], apiVersions: [v1], operations: [CREATE, UPDATE], resources: [pods, pods/ephemeralcontainers]}]
  validations:
    - expression: >-
        size(object.spec.containers) == 1 &&
        (!has(object.spec.initContainers) || size(object.spec.initContainers) == 0) &&
        (!has(object.spec.ephemeralContainers) || size(object.spec.ephemeralContainers) == 0) &&
        object.spec.containers.all(c, c.name == 'primary' && c.image == '${img}' &&
          has(c.command) && c.command == ['/writer-gate','cluster'] && (!has(c.args) || size(c.args) == 0) &&
          c.volumeMounts.exists(m, m.name == 'gate' && m.mountPath == '/writer-gate' && has(m.readOnly) && m.readOnly && !has(m.subPath) && !has(m.subPathExpr)) &&
          c.volumeMounts.exists(m, m.name == 'lock' && m.mountPath == '/run/vpn-owner/writer.lock' && has(m.readOnly) && m.readOnly && !has(m.subPath) && !has(m.subPathExpr))) &&
        object.spec.volumes.exists(v, v.name == 'gate' && has(v.hostPath) && v.hostPath.path == '${lab}/gate' && v.hostPath.type == 'File') &&
        object.spec.volumes.exists(v, v.name == 'lock' && has(v.hostPath) && v.hostPath.path == '${d}/lock' && v.hostPath.type == 'File')
      message: nl-migration-requires-gated-primary
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata: {name: nl-migration-gated}
spec:
  policyName: nl-migration-gated
  validationActions: [Deny]
  matchResources:
    namespaceSelector: {matchExpressions: [{key: kubernetes.io/metadata.name, operator: In, values: [nl-migration, nl-policy-control]}]}
EOF
# Require the lasting policy's own denial while freeze still applies.
for _ in {1..30}; do
  "${k[@]}" -n nl-policy-control run fence-test --image="${img}" --restart=Never --dry-run=server >/dev/null 2>"${d}/guard-deny" || :
  grep -q nl-migration-requires-gated-primary "${d}/guard-deny" && break
  sleep 1
done
grep -q nl-migration-requires-gated-primary "${d}/guard-deny"
"${k[@]}" delete validatingadmissionpolicybinding nl-migration-freeze
"${k[@]}" delete validatingadmissionpolicy nl-migration-freeze
# Replay the previously valid legacy command as a reconciler would. No pod labels
# are used for matching the protection. A new ReplicaSet must fail Pod CREATE.
"${n[@]}" patch deploy primary --type=json -p='[{"op":"replace","path":"/spec/template/spec/containers/0/command","value":["/app/DockerEntrypoint.sh"]}]'
"${n[@]}" scale deploy/primary --replicas=1
for _ in {1..45}; do
  "${n[@]}" get events --field-selector reason=FailedCreate -o json | grep -q nl-migration-requires-gated-primary && break
  sleep 1
done
"${n[@]}" get events --field-selector reason=FailedCreate -o json | grep -q nl-migration-requires-gated-primary
sample9=$("${n[@]}" get pods -o name)
[[ -z ${sample9} ]]
await_writer gated
"${n[@]}" patch deploy primary --type=json -p='[{"op":"replace","path":"/spec/template/spec/containers/0/command","value":["/writer-gate","cluster"]}]'
for _ in {1..60}; do
  "${n[@]}" logs deploy/primary 2>/dev/null | grep -q 'writer interlock not acquired' && break
  sleep 1
done
"${n[@]}" logs deploy/primary | grep -q 'writer interlock not acquired'
await_writer gated
if [[ $# == 1 ]]; then
  # Exercise an actual kubelet/containerd-bearing voter, not an agentless server.
  owner=$(writer)
  native=${owner%% *}
  sample8=$(systemctl show nl-commission-native -p MainPID --value)
  [[ ${sample8} == "${native}" ]]
  ctl=$(find /var/tmp/etcd-tools.* -name etcdctl -type f | head -1)
  member() {
    local tls="${lab}/k3s/server/tls/etcd"
    "${ctl}" --endpoints=https://127.0.0.1:2379 --cacert="${tls}/server-ca.crt" --cert="${tls}/client.crt" --key="${tls}/client.key" --command-timeout=5s endpoint status -w json | python3 -c 'import json,sys;s=json.load(sys.stdin)[0]["Status"];m=s["header"]["member_id"];assert s["leader"]==m;print(m)'
  }
  id=$(member)
  db=$(stat -c '%d:%i' "${d}/db/x-ui.db")
  uid=$("${n[@]}" get cm migration-write -o jsonpath='{.metadata.uid}')
  panel() { nsenter -t "${native}" -n -- curl -fsS --max-time 2 http://127.0.0.1:2053/ -o /dev/null; }
  panel
  systemctl restart --no-block migration-voter
  # Sample actual service while K3s changes PID; not a claim about all sessions.
  for _ in {1..100}; do
    panel
    sample7=$(writer)
    [[ ${sample7} == "${owner}" ]]
    if flock -n "${d}/lock" true; then exit 1; fi
    next=$(systemctl show migration-voter -p MainPID --value)
    if [[ ${next} -gt 1 && ${next} != "${pid}" ]] && "${k[@]}" get --raw=/readyz >/dev/null 2>&1; then break; fi
    sleep 0.25
  done
  sample6=$(member)
  sample5=$(stat -c '%d:%i' "${d}/db/x-ui.db")
  [[ ${next} -gt 1 && ${next} != "${pid}" && ! -e /proc/${pid} && ${sample6} == "${id}" && ${sample5} == "${db}" ]]
  pid=${next}
  sample4=$("${n[@]}" get cm migration-write -o jsonpath='{.metadata.uid}')
  [[ ${sample4} == "${uid}" ]]
  "${n[@]}" create cm restarted-writer-vote --from-literal=value=native-active
  # Require a fresh post-restart pod attempt rather than reading historical logs.
  oldpod=$("${n[@]}" get pod -l app=primary -o jsonpath='{.items[0].metadata.uid}')
  [[ -n ${oldpod} ]]
  "${n[@]}" delete pod -l app=primary --wait=true
  for _ in {1..60}; do
    if "${n[@]}" logs deploy/primary 2>/dev/null | grep -q 'writer interlock not acquired'; then break; fi
    sleep 1
  done
  "${n[@]}" logs deploy/primary | grep -q 'writer interlock not acquired'
  newpod=$("${n[@]}" get pod -l app=primary -o jsonpath='{.items[0].metadata.uid}')
  sample3=$(writer)
  [[ -n ${newpod} && ${newpod} != "${oldpod}" && ${sample3} == "${owner}" ]]
  panel
  echo 'Single embedded voter restarted: same member ID, native PID/DB/lock retained, panel answered, new Pod refused, API write accepted'
fi
python3 -I /run/nl-coordinated-handback.py "${d}"
"${n[@]}" rollout status deploy/primary --timeout=120s
await_writer gated
p=$(writer)
grep -q kubepods "/proc/${p%% *}/cgroup"
sample2=$(systemctl show migration-voter -p MainPID --value)
sample1=$("${n[@]}" get cm migration-write -o jsonpath='{.data.value}')
[[ ${sample2} == "${pid}" && ${sample1} == native-active ]]
"${k[@]}" get --raw=/readyz
"${k[@]}" delete ns nl-migration nl-policy-control --wait=true
"${k[@]}" delete validatingadmissionpolicybinding nl-migration-gated
"${k[@]}" delete validatingadmissionpolicy nl-migration-gated
rm "${unit}"
systemctl daemon-reload
k3s ctr images unmount "${d}/root" >/dev/null
systemctl stop migration-voter
rm -rf -- "${d}"
echo ' legacy restarters denied, gated handback verified'
