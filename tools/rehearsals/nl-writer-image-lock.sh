#!/bin/bash
# Disposable fixture prepared with real-writer-lab K3s and a locally built gate.
set -euo pipefail
observed0=$(hostname); [[ ${observed0} == lima-ingress-cni-evening && ${EUID} == 0 ]]
d=$(cat /run/real-writer-path); [[ ${d} == /var/tmp/real-writer.* && -x ${d}/gate ]]
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
ctr(){ k3s ctr "$@"; }
launch(){ local name=$1 role=$2; ctr run --detach --mount "type=bind,src=${d}/gate,dst=/writer-gate,options=rbind:ro" --mount "type=bind,src=${d}/lock,dst=/run/vpn-owner/writer.lock,options=rbind:ro" --mount "type=bind,src=${d}/db,dst=/etc/x-ui,options=rbind:rw" "${img}" "${name}" /writer-gate "${role}"; }
stop(){ ctr tasks kill --signal SIGKILL --all "$1"; }
for role in cluster native;do
 name=writer-${role}; launch "${name}" "${role}" >"${d}/${name}.log" 2>&1
 # Require the actual SQLite user (not only the entrypoint shell) to own both inodes.
 found=0
 for _ in {1..40};do
  pids=$(ctr tasks ps "${name}"|awk 'NR>1 {print $1}')
  for pid in ${pids};do
   observed0=$(cat /proc/"${pid}"/comm 2>/dev/null) || continue; [[ ${observed0} == x-ui ]] || continue
   hasdb=0;haslock=0
   for f in /proc/"${pid}"/fd/*;do [[ ${f} -ef ${d}/db/x-ui.db ]] && hasdb=1; [[ ${f} -ef ${d}/lock ]] && haslock=1;done
   if ((hasdb && haslock));then found=1;break;fi
  done
  ((found)) && break;sleep 1
 done
 [[ ${found} == 1 ]]; if flock -n "${d}/lock" true;then exit 1;fi
 other=native; [[ ${role} == native ]] && other=cluster
 # Synchronous contender must exit at the gate, not enter x-ui or touch the DB.
 if timeout 8 k3s ctr run --rm --mount "type=bind,src=${d}/gate,dst=/writer-gate,options=rbind:ro" --mount "type=bind,src=${d}/lock,dst=/run/vpn-owner/writer.lock,options=rbind:ro" "${img}" deny-"${role}" /writer-gate "${other}" >"${d}/deny-${role}.log" 2>&1;then exit 1;fi
 grep -q 'writer interlock not acquired' "${d}/deny-${role}.log"; stop "${name}"; flock -w 8 "${d}/lock" true; echo "${role}: writer held DB and interlock; contender denied; interlock released after exit"
done
