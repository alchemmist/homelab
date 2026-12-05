#!/bin/bash
# Disposable Lima VM only. Fresh embedded etcd and synthetic SQLite; no live assets.
set -euo pipefail
observed0=$(hostname); [[ ${observed0} == lima-ingress-cni-evening && ${EUID} == 0 ]]
! systemctl is-active --quiet k3s || exit 1
[[ ! -e /etc/homelab-vpn-failover && ! -e /srv/x-ui-lab/db ]]
d=$(mktemp -d /var/tmp/writer-lab.XXXXXXXX); export KUBECONFIG="${d}/k"
k(){ k3s kubectl --request-timeout=8s "$@"; }
cleanup(){ systemctl stop writer-lab-native.service 2>/dev/null || :; systemctl stop writer-lab.service || :; }
trap cleanup EXIT
mkdir "${d}/owner" "${d}/data"; touch "${d}/owner/cluster"
cat >"${d}/data/test.py" <<'PY'
import sqlite3, sys, time
root, role = sys.argv[1:]
with sqlite3.connect(root + '/fixture.db') as db:
    db.execute('create table if not exists events(role text not null)')
    while True:
        db.execute('insert into events values (?)', (role,)); db.commit(); time.sleep(.2)
PY
systemd-run --collect --unit=writer-lab k3s server --cluster-init --data-dir "${d}/k3s" --write-kubeconfig "${d}/k" --node-name writer-lab --disable traefik --disable servicelb --disable metrics-server --disable coredns --disable local-storage --disable-network-policy
for _ in {1..60};do k3s kubectl --request-timeout=8s get --raw=/readyz >/dev/null 2>&1 && break;sleep 1;done
k create namespace writer-lab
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
      terminationGracePeriodSeconds: 1
      containers:
      - name: primary
        image: python:3.12-alpine
        command: [/bin/sh, -ec, 'until test -f /run/vpn-owner/cluster; do sleep 0.2; done; exec python /db/test.py /db cluster']
        volumeMounts: [{name: owner, mountPath: /run/vpn-owner, readOnly: true}, {name: data, mountPath: /db}]
      volumes: [{name: owner, hostPath: {path: ${d}/owner, type: Directory}}, {name: data, hostPath: {path: ${d}/data, type: Directory}}]
YAML
cat >"${d}/count-rows" <<'COUNT'
#!/bin/bash
set -eu
python3 -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True).execute("select count(*) from events where role=?",(sys.argv[2],)).fetchone()[0])' "$1" "$2"
COUNT
rows(){ bash "${d}/count-rows" "${d}/data/fixture.db" "$1"; }
wait_writer(){ for _ in {1..60}; do value=$(bash "${d}/count-rows" "${d}/data/fixture.db" "$1" 2>/dev/null) || value=0; [[ ${value} -gt "$2" ]] && return; sleep 1;done;return 1; }
k -n writer-lab rollout status deploy/primary --timeout=120s; wait_writer cluster 0
pid=$(systemctl show writer-lab -p MainPID --value); uid=$(k -n writer-lab get pod -l app=primary -o jsonpath='{.items[0].metadata.uid}')
# Require the candidate controller to be staged explicitly, outside the pod.
: "${WRITER_CONTROLLER:?path to staged runtime/server.py}"
verify_idle(){ python3 -I - "${WRITER_CONTROLLER}" "${d}/data/fixture.db" "$1" <<'PYTHON'
import importlib.util,sys
spec=importlib.util.spec_from_file_location('server',sys.argv[1]);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
c=m.Watchdog({'databases':[sys.argv[2]]})
try: c.verify_database_idle()
except RuntimeError as err:
    if sys.argv[3]!='busy' or 'still open' not in str(err): raise
else:
    if sys.argv[3]!='idle': raise RuntimeError('live writer escaped veto')
PYTHON
}
rm "${d}/owner/cluster"
# Lost stop acknowledgement: never infer old-owner exit from permit removal.
verify_idle busy
k -n writer-lab delete pod -l app=primary --wait=true
k -n writer-lab rollout status deploy/primary --timeout=60s
next=$(k -n writer-lab get pod -l app=primary -o jsonpath='{.items[0].metadata.uid}'); [[ -n ${next} && ${next} != "${uid}" ]]
verify_idle idle
c=$(rows cluster);systemd-run --collect --unit=writer-lab-native python3 "${d}/data/test.py" "${d}/data" native;wait_writer native 0
# Also replace the held pod while the native writer is already active.
k -n writer-lab delete pod -l app=primary --wait=true; k -n writer-lab rollout status deploy/primary --timeout=60s
k -n writer-lab create configmap voter-write --from-literal=value=native-active
sleep 2; observed0=$(rows cluster); observed1=$(rows native); [[ ${observed0} == "${c}" && ${observed1} -gt 1 ]]
pod=$(k -n writer-lab get pod -l app=primary -o name); k -n writer-lab exec -i "${pod}" -- sh -es <<'POD'
test ! -e /run/vpn-owner/cluster; for f in /proc/[0-9]*/fd/*; do case "$(readlink "$f" || :)" in /db/fixture.db*) exit 1;; esac; done
POD
systemctl stop writer-lab-native; n=$(rows native); touch "${d}/owner/cluster"; wait_writer cluster "${c}"; observed0=$(rows native); observed1=$(systemctl show writer-lab -p MainPID --value); [[ ${observed0} == "${n}" && ${observed1} == "${pid}" ]]; k -n writer-lab get cm voter-write -o jsonpath='{.data.value}'; k get --raw=/readyz; echo ' synthetic writer exclusion passed'
