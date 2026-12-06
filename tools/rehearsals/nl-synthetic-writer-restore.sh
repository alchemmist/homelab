#!/bin/bash
# New disposable DB only. Never read a live subscriber DB, cert or kubeconfig.
set -euo pipefail
sample2=$(hostname)
[[ ${sample2} == lima-ingress-cni-evening && ${EUID} == 0 ]] || exit 2
umask 077
lab=/var/tmp/real-writer.snNve0nj
export KUBECONFIG="${lab}/k"
d=$(mktemp -d /var/tmp/nl-restore.XXXXXXXX)
mkdir "${d}"/{source,restored,root}
img=ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b
systemd-run --collect --unit=restore-voter k3s server --cluster-init --data-dir "${lab}/k3s" --write-kubeconfig "${KUBECONFIG}" --disable traefik --disable servicelb --disable metrics-server --disable coredns --disable local-storage
for _ in {1..60}; do
  k3s kubectl get --raw=/readyz 2>/dev/null && break
  sleep 1
done
pid=$(systemctl show restore-voter -p MainPID --value)
[[ ${pid} -gt 1 ]]
k3s ctr images mount --rw "${img}" "${d}/root" >/dev/null
start() { systemd-run --collect --unit="nl-restore-$1" -p "RootDirectory=${d}/root" -p PrivateNetwork=yes -p MountAPIVFS=yes -p WorkingDirectory=/app -p "BindPaths=${d}/$1:/etc/x-ui" /app/x-ui; }
check_panel() {
  local p
  p=$(systemctl show "nl-restore-$1" -p MainPID --value)
  [[ ${p} =~ ^[1-9][0-9]+$ ]] && [[ /proc/${p}/exe -ef ${d}/root/app/x-ui ]] && ! [[ /proc/${p}/ns/net -ef /proc/1/ns/net ]] && nsenter -t "${p}" -n -- curl -fsS --max-time 2 http://127.0.0.1:2053/ -o /dev/null
}
start source
for _ in {1..40}; do
  set +e
  (
    set -e
    check_panel source
  ) 2>/dev/null
  rc=$?
  set -e
  if ((rc == 0)); then break; fi
  sleep 1
done
check_panel source
python3 - "${d}" <<'PY'
import sys,sqlite3,pathlib,secrets,shutil
base=pathlib.Path(sys.argv[1]);p=base/'source/x-ui.db';token=secrets.token_hex(24)
with sqlite3.connect(p) as src:
 assert src.execute('pragma journal_mode').fetchone()==('wal',)
 assert src.execute('select count(*) from sqlite_master where name in (\'settings\',\'inbounds\',\'users\')').fetchone()==(3,)
 src.execute('create table rehearsal_only(k text primary key)');src.commit();src.execute('pragma wal_checkpoint(truncate)');src.execute('pragma wal_autocheckpoint=0');src.execute('insert into rehearsal_only values (?)',(token,));src.commit()
 # Negative control: a main-file-only copy loses the committed WAL row.
 neg=base/'main-only.db';shutil.copyfile(p,neg)
 with sqlite3.connect(neg) as ctl: assert ctl.execute('select count(*) from rehearsal_only').fetchone()==(0,)
 with sqlite3.connect(base/'snapshot.db') as dest:src.backup(dest,pages=128,sleep=.1);assert dest.execute('pragma integrity_check').fetchall()==[('ok',)] and dest.execute('select k from rehearsal_only').fetchone()==(token,)
 src.execute('delete from rehearsal_only');src.commit()
(base/'expected').write_text(token);shutil.copyfile(base/'snapshot.db',base/'restored/x-ui.db')
PY
start restored
for _ in {1..40}; do
  set +e
  (
    set -e
    check_panel restored
  ) 2>/dev/null
  rc=$?
  set -e
  if ((rc == 0)); then break; fi
  sleep 1
done
check_panel restored
python3 - "${d}" <<'PY'
import pathlib,sys,sqlite3
b=pathlib.Path(sys.argv[1]);p=b/'restored/x-ui.db';assert not p.samefile(b/'source/x-ui.db')
with sqlite3.connect(p) as con:
 assert con.execute('select k from rehearsal_only').fetchone()==((b/'expected').read_text(),);assert con.execute('pragma integrity_check').fetchone()==('ok',);con.execute('insert into rehearsal_only values (?)',('post-restore-write',));con.commit()
with sqlite3.connect(b/'source/x-ui.db') as src:assert src.execute('select count(*) from rehearsal_only').fetchone()==(0,)
PY
check_panel source
check_panel restored
sample1=$(systemctl show restore-voter -p MainPID --value)
[[ ${sample1} == "${pid}" ]]
systemctl stop nl-restore-source nl-restore-restored
k3s ctr images unmount "${d}/root" >/dev/null
systemctl stop restore-voter
rm -rf -- "${d}"
echo 'Synthetic online SQLite restore: WAL negative control, exact image start, isolated panels and independent write passed'
