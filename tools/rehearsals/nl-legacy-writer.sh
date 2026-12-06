#!/bin/bash
# Legacy-to-gated migration fault control; no live application or subscriber data.
set -euo pipefail
host=$(hostname); [[ ${host} == lima-ingress-cni-evening && ${EUID} == 0 ]]
: "${LAB_DATA:?disposable cached K3s image store required}"
[[ ${LAB_DATA} =~ ^/var/tmp/real-writer\.[[:alnum:]]{8}$ && -x ${LAB_DATA}/gate && -f /run/writer-controller.py ]]
d=$(mktemp -d /var/tmp/legacy-writer.XXXXXXXX); export KUBECONFIG="${LAB_DATA}/k"
cleanup(){ systemctl stop legacy-voter || :; }
trap cleanup EXIT
systemd-run --collect --unit=legacy-voter k3s server --cluster-init --data-dir "${LAB_DATA}/k3s" --write-kubeconfig "${KUBECONFIG}" --disable traefik --disable servicelb --disable metrics-server --disable coredns --disable local-storage
for _ in {1..60};do k3s kubectl get --raw=/readyz 2>/dev/null && break;sleep 1;done
pid=$(systemctl show legacy-voter -p MainPID --value); mkdir "${d}/db"; install -m0444 /dev/null "${d}/lock"
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
c(){ k3s ctr "$@"; }
c run --detach --mount "type=bind,src=${d}/db,dst=/etc/x-ui,options=rbind:rw" "${img}" old-writer /app/DockerEntrypoint.sh </dev/null >"${d}/old.log" 2>&1
for _ in {1..60};do [[ -s ${d}/db/x-ui.db ]] && break;sleep 1;done
# The legacy process is serving without flock. A successful lock probe is misleading.
flock -n "${d}/lock" true
inspect(){ python3 -I - "${d}/db/x-ui.db" "$1" <<'PY'
import importlib.util,sys
s=importlib.util.spec_from_file_location('watchdog','/run/writer-controller.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
w=m.Watchdog({'databases':[sys.argv[1]]})
try:w.verify_database_idle()
except RuntimeError as err:
    if sys.argv[2]!='busy' or 'still open' not in str(err):raise
else:
    if sys.argv[2]!='idle':raise RuntimeError('unlocked legacy writer escaped veto')
PY
}
inspect busy
# In this fixture there is no restarter. In production the admission fence must
# also prevent pod recreation, systemd restart and reconciliation during migration.
c tasks kill --all --signal SIGKILL old-writer
c tasks rm old-writer; c containers rm old-writer; inspect idle
c run --detach --mount "type=bind,src=${LAB_DATA}/gate,dst=/writer-gate,options=rbind:ro" --mount "type=bind,src=${d}/lock,dst=/run/vpn-owner/writer.lock,options=rbind:ro" --mount "type=bind,src=${d}/db,dst=/etc/x-ui,options=rbind:rw" "${img}" gated-writer /writer-gate native </dev/null >"${d}/new.log" 2>&1
for _ in {1..40};do if ! flock -n "${d}/lock" true;then break;fi;sleep 1;done
if flock -n "${d}/lock" true;then exit 1;fi
for _ in {1..40};do if k3s ctr tasks ps gated-writer |grep -q '[0-9]';then break;fi;sleep 1;done
sleep 2;inspect busy; k3s kubectl create cm legacy-migration-write --from-literal=value=gated
observed=$(systemctl show legacy-voter -p MainPID --value); [[ ${observed} == "${pid}" ]];k3s kubectl get --raw=/readyz
c tasks kill --all --signal SIGKILL gated-writer; c tasks rm gated-writer; c containers rm gated-writer; inspect idle; flock -n "${d}/lock" true
rm -rf -- "${d}/db"; rm -f -- "${d}/old.log" "${d}/new.log"; echo ' legacy veto and post-drain gated migration passed'
