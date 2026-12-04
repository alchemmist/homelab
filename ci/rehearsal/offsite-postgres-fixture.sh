#!/usr/bin/env bash
# Real PostgreSQL tools on disposable synthetic data only. No cluster credentials.
set -euo pipefail
user_id=$(id -u)
[[ $# == 0 && ${user_id} != 0 ]]
umask 077
root=$(mktemp -d /tmp/pg-offsite.XXXXXXXX); remote=''; pg="${root}/data"
sshargs=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5)
trap 'if [[ -f "${pg}/postmaster.pid" ]]; then pg_ctl -D "${pg}" -m fast -w stop >/dev/null || true; fi; rm -rf -- "${root}"' EXIT
cd "${root}"; mkdir sock bundle
unset PGOPTIONS PGSERVICE PGSERVICEFILE PGHOSTADDR PGDATABASE PGPASSWORD
: > "${root}/pgpass"
export PGHOST="${root}/sock" PGPORT=54971 PGUSER=fixture PGPASSFILE="${root}/pgpass"
boot(){ initdb -D "${pg}" -U fixture -A trust --no-locale >/dev/null; pg_ctl -D "${pg}" -l "${root}/postgres.log" -o "-c listen_addresses='' -k ${PGHOST} -p ${PGPORT}" -w start >/dev/null; }
boot
openssl rand 32768 > bundle/attachment
openssl rand 32 > bundle/application-key
hash(){ shasum -a 256 "${1}" | awk '{print $1}'; }
attachment=$(hash bundle/attachment); key=$(hash bundle/application-key)
psql -X -v ON_ERROR_STOP=1 -d postgres >/dev/null <<SQL
CREATE TABLE attachment(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, digest text NOT NULL);
INSERT INTO attachment(digest) VALUES ('${attachment}');
SQL
pg_dump --format=custom --no-owner --no-acl -d postgres -f bundle/db.dump
openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=fixture-only -keyout recipient.key -out recipient.crt 2>/dev/null
tar -cf bundle.tar -C bundle db.dump attachment application-key
expected=$(hash bundle.tar); openssl cms -encrypt -binary -aes-256-gcm -outform DER -in bundle.tar -out bundle.cms recipient.crt
remote=$(ssh "${sshargs[@]}" socrat-4 'umask 077; mktemp -d /var/tmp/pg-fixture.XXXXXXXX')
[[ ${remote} =~ ^/var/tmp/pg-fixture\.[a-zA-Z0-9]{8}$ ]]
# The wipe script reads the validated path as its only argument.
wipe=$(cat <<'SH'
set -e
rm -f -- "$1/bundle.cms"
rmdir -- "$1"
test ! -e "$1"
SH
)
wipe_cmd=$(python3 -c 'import shlex,sys; print(shlex.join(sys.argv[1:]))' bash -c "${wipe}" bash "${remote}")
trap 'if [[ -f "${pg}/postmaster.pid" ]]; then pg_ctl -D "${pg}" -m fast -w stop >/dev/null || true; fi; rm -rf -- "${root}"; ssh -T "${sshargs[@]}" socrat-4 "${wipe_cmd}"' EXIT
scp -q "${sshargs[@]}" bundle.cms "socrat-4:${remote}/bundle.cms"
pg_ctl -D "${pg}" -m fast -w stop >/dev/null; rm -rf "${pg}" bundle bundle.tar bundle.cms
fetch=$(cat <<'SH'
set -e
m=$(stat -c %a "$1/bundle.cms")
test "$m" = 600
cat "$1/bundle.cms"
SH
)
fetch_cmd=$(python3 -c 'import shlex,sys; print(shlex.join(sys.argv[1:]))' bash -c "${fetch}" bash "${remote}")
ssh -T "${sshargs[@]}" socrat-4 "${fetch_cmd}" > retrieved.cms
openssl cms -decrypt -binary -inform DER -in retrieved.cms -inkey recipient.key -out restore.tar
actual=$(hash restore.tar)
[[ ${actual} == "${expected}" ]]; mkdir restored; tar -xf restore.tar -C restored
boot; createdb restored; pg_restore --exit-on-error --single-transaction --no-owner --no-acl -d restored restored/db.dump
row=$(psql -XAt -v ON_ERROR_STOP=1 -d restored -c 'SELECT digest FROM attachment WHERE id=1')
attach_digest=$(hash restored/attachment); key_digest=$(hash restored/application-key)
[[ ${row} == "${attach_digest}" && ${key_digest} == "${key}" ]]
sequence=$(psql -XAtq -v ON_ERROR_STOP=1 -d restored -c "INSERT INTO attachment(digest) VALUES ('sequence-test') RETURNING id")
[[ ${sequence} == 2 ]]
pg_ctl -D "${pg}" -m fast -w stop >/dev/null
printf '%s\n' 'Synthetic PostgreSQL database restored into fresh cluster; attachment, key and identity sequence matched.'
cd /
