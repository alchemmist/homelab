#!/bin/bash
# Disposable embedded voter. Synthetic DB, namespace-only admission, fixture units only.
set -euo pipefail
[[ $(hostname) == lima-ingress-cni-evening && ${EUID} == 0 ]] || exit 2
lab=/var/tmp/real-writer.snNve0nj
export KUBECONFIG="${lab}/k"
k(){ k3s kubectl --request-timeout=12s "$@"; }
n(){ k -n nl-migration "$@"; }
d=$(mktemp -d /var/tmp/nl-commission.XXXXXXXX); mkdir "${d}/db" "${d}/root"; install -m0444 /dev/null "${d}/lock"
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
systemd-run --collect --unit=migration-voter k3s server --cluster-init --data-dir "${lab}/k3s" --write-kubeconfig "${KUBECONFIG}" --disable traefik --disable servicelb --disable metrics-server --disable coredns --disable local-storage
for _ in {1..60};do k get --raw=/readyz 2>/dev/null && break;sleep 1;done
pid=$(systemctl show migration-voter -p MainPID --value); [[ ${pid} -gt 1 ]]; k create ns nl-migration
k3s ctr images mount --rw "${img}" "${d}/root" >/dev/null
unit=/run/systemd/system/nl-legacy-fixture.service
[[ ! -e ${unit} && ! -L ${unit} ]]; cat >"${unit}" <<EOF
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
cat <<EOF | k create -f -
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
writer(){ python3 - "$d" <<'PY'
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
await_writer(){ for _ in {1..60};do [[ $(writer) =~ ^[0-9]+\ $1$ ]] && return;sleep 1;done;return 1; }
await_writer legacy; flock -n "${d}/lock" true
# Actual systemd start must be impossible, not just disabled at boot.
mv "${unit}" "${d}/old.service";ln -s /dev/null "${unit}";systemctl daemon-reload
if systemctl start nl-legacy-fixture;then exit 1;fi
[[ $(systemctl show nl-legacy-fixture -p LoadState --value) == masked ]]
cat <<'EOF' | k apply -f -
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
for _ in {1..30}; do n run fence-test --image="$img" --restart=Never --dry-run=server 2>"${d}/deny" >/dev/null || grep -q nl-migration-pod-freeze "${d}/deny" && { grep -q nl-migration-pod-freeze "${d}/deny" && break; };sleep 1;done
grep -q nl-migration-pod-freeze "${d}/deny"
n scale deploy/primary --replicas=0;n wait --for=delete pod -l app=primary --timeout=90s
n scale deploy/primary --replicas=1
for _ in {1..30};do n get events --field-selector reason=FailedCreate -o json | grep -q nl-migration-pod-freeze && break;sleep 1;done
n get events --field-selector reason=FailedCreate -o json|grep -q nl-migration-pod-freeze
[[ -z $(n get pods -o name) && -z $(writer) ]]; python3 -I - "${d}/db/x-ui.db" <<'PY'
import runpy,sys
runpy.run_path('/run/writer-controller.py')['Watchdog']({'databases':[sys.argv[1]]}).verify_database_idle()
PY
n scale deploy/primary --replicas=0
n patch deploy primary --type=json -p='[{"op":"replace","path":"/spec/template/spec/containers/0/command","value":["/writer-gate","cluster"]}]'
# Start real gated native while both legacy restarters remain denied.
systemd-run --collect --unit=nl-commission-native -p "RootDirectory=${d}/root" -p PrivateNetwork=yes -p MountAPIVFS=yes -p WorkingDirectory=/app -p "BindPaths=${d}/db:/etc/x-ui" -p "BindReadOnlyPaths=${lab}/gate:/writer-gate ${d}/lock:/run/vpn-owner/writer.lock" /writer-gate native
await_writer gated; ! flock -n "${d}/lock" true || exit 1
n create cm migration-write --from-literal=value=native-active
# Only the explicitly reviewed fixture Deployment remains. Never generalize this
# removal to production admission where stale manifests may be reconciled.
k delete validatingadmissionpolicybinding nl-migration-freeze;k delete validatingadmissionpolicy nl-migration-freeze
n scale deploy/primary --replicas=1
for _ in {1..60};do n logs deploy/primary 2>/dev/null|grep -q 'writer interlock not acquired' && break;sleep 1;done
n logs deploy/primary|grep -q 'writer interlock not acquired';await_writer gated
systemctl stop nl-commission-native;n rollout status deploy/primary --timeout=120s;await_writer gated
p=$(writer);grep -q kubepods "/proc/${p%% *}/cgroup";[[ $(systemctl show migration-voter -p MainPID --value) == "$pid" && $(n get cm migration-write -o jsonpath='{.data.value}') == native-active ]];k get --raw=/readyz
k delete ns nl-migration --wait=true;rm "${unit}";systemctl daemon-reload;k3s ctr images unmount "${d}/root" >/dev/null;systemctl stop migration-voter;rm -rf -- "${d}";echo ' legacy restarters denied, gated handback verified, voter unchanged'
