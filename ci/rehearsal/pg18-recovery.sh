#!/usr/bin/env bash
# Disposable hosted fixtures only. No cluster endpoints or production data.
set -euo pipefail
[[ ${RUNNER_ENVIRONMENT:-} == github-hosted && $# == 1 ]]; umask 077
img=ghcr.io/cloudnative-pg/postgresql:18.7-system-trixie@sha256:13f5dc1b42c5d96233724be976740df031136ca013f98a56a2877a62b362b453
: "${RUNNER_TEMP:?}"
base=${RUNNER_TEMP}/fixture; mkdir -p "${base}"; cd "${base}"
if [[ $1 == recipient ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=PUBLIC-TEST-ONLY -keyout disposable.key -out public.crt 2>/dev/null; exit
fi
[[ $1 == source || $1 == restore ]]; name=fixture-pg18
trap 'docker rm -fv "${name}" >/dev/null 2>&1 || true' EXIT
docker run -d --name "${name}" --network none --user postgres --entrypoint sh "${img}" -ec 'd=$(mktemp -d); initdb -D "$d" --no-locale -A trust >/dev/null; exec postgres -D "$d" -k /tmp -c listen_addresses=""' >/dev/null
pg(){ docker exec -i "${name}" "$@"; }
for _ in {1..30}; do
  pg pg_isready -qh /tmp; rc=$?
  if [[ ${rc} -eq 0 ]]; then break; fi
  sleep .3
done
sql(){ pg psql -XAtq -h /tmp -U postgres -v ON_ERROR_STOP=1 "$@"; }
ver=$(sql -c "show server_version_num")
[[ ${ver} == 180007 ]]
if [[ $1 == source ]]; then
  [[ ! -e disposable.key ]]; mkdir bundle; openssl rand 32768 >bundle/attachment; openssl rand 32 >bundle/app-key
  digest=$(sha256sum bundle/attachment|cut -d' ' -f1); key=$(sha256sum bundle/app-key|cut -d' ' -f1)
  sql -c "CREATE TABLE fixture(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, digest text, key_digest text); INSERT INTO fixture(digest,key_digest) VALUES ('${digest}','${key}');"
  pg pg_dump -Fc -h /tmp -U postgres postgres > bundle/db.dump
  tar -C bundle -cf - attachment app-key db.dump | openssl cms -encrypt -binary -aes-256-gcm -outform DER -out bundle.cms public.crt
  rm -rf bundle
else
  openssl cms -decrypt -binary -inform DER -in bundle.cms -inkey disposable.key -out restore.tar
  mkdir restored; tar -C restored -xf restore.tar
  pg pg_restore --exit-on-error --single-transaction --no-owner --no-acl -h /tmp -U postgres -d postgres < restored/db.dump
  got=$(sql -c "SELECT digest||':'||key_digest FROM fixture WHERE id=1")
  want_a=$(sha256sum restored/attachment | cut -d" " -f1)
  want_b=$(sha256sum restored/app-key | cut -d" " -f1)
  want="${want_a}:${want_b}"
  [[ ${got} == "${want}" ]]
  newid=$(sql -c "INSERT INTO fixture DEFAULT VALUES RETURNING id")
[[ ${newid} == 2 ]]; rm -rf restored restore.tar disposable.key
  echo 'PostgreSQL 18.7 restored from source-independent synthetic recipient and encrypted archive'
fi
