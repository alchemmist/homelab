#!/usr/bin/env bash
# Disposable hosted fixtures only. No cluster endpoints or production data.
set -euo pipefail
[[ ${RUNNER_ENVIRONMENT:-} == github-hosted && $# == 1 ]]; umask 077
: "${RUNNER_TEMP:?set by the Actions runner}"
img=ghcr.io/cloudnative-pg/postgresql:18.7-system-trixie@sha256:13f5dc1b42c5d96233724be976740df031136ca013f98a56a2877a62b362b453
base="${RUNNER_TEMP}/fixture"; mkdir -p "${base}"; cd "${base}"
if [[ ${1} == recipient ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=PUBLIC-TEST-ONLY -keyout disposable.key -out public.crt 2>/dev/null; exit
fi
[[ ${1} == source || ${1} == restore ]]; name=fixture-pg18
trap 'docker rm -fv "${name}" >/dev/null 2>&1 || true' EXIT
docker run -d --name "${name}" --network none --user postgres --entrypoint sh "${img}" -ec 'd=$(mktemp -d); initdb -D "$d" --no-locale -A trust >/dev/null; exec postgres -D "$d" -k /tmp -c listen_addresses=""' >/dev/null
pg(){ docker exec -i "${name}" "$@"; }
ready=false
for _ in {1..30}; do
  if docker exec -i "${name}" pg_isready -qh /tmp; then ready=true; break; fi
  sleep .3
done
[[ ${ready} == true ]]
sql(){ pg psql -XAtq -h /tmp -U postgres -v ON_ERROR_STOP=1 "$@"; }
version=$(sql -c 'show server_version_num')
[[ ${version} == 180007 ]]
hash(){ sha256sum "${1}" | awk '{print $1}'; }
if [[ ${1} == source ]]; then
  [[ ! -e disposable.key ]]; mkdir bundle; openssl rand 32768 >bundle/attachment; openssl rand 32 >bundle/app-key
  digest=$(hash bundle/attachment); key=$(hash bundle/app-key)
  sql -c "CREATE TABLE fixture(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, digest text, key_digest text); INSERT INTO fixture(digest,key_digest) VALUES ('${digest}','${key}');"
  pg pg_dump -Fc -h /tmp -U postgres postgres > bundle/db.dump
  tar -C bundle -cf - attachment app-key db.dump | openssl cms -encrypt -binary -aes-256-gcm -outform DER -out bundle.cms public.crt
  rm -rf bundle
else
  openssl cms -decrypt -binary -inform DER -in bundle.cms -inkey disposable.key -out restore.tar
  mkdir restored; tar -C restored -xf restore.tar
  pg pg_restore --exit-on-error --single-transaction --no-owner --no-acl -h /tmp -U postgres -d postgres < restored/db.dump
  digest=$(hash restored/attachment); key=$(hash restored/app-key)
  row=$(sql -c "SELECT digest||':'||key_digest FROM fixture WHERE id=1")
  [[ ${row} == "${digest}:${key}" ]]
  sequence=$(sql -c 'INSERT INTO fixture DEFAULT VALUES RETURNING id')
  [[ ${sequence} == 2 ]]; rm -rf restored restore.tar disposable.key
  echo 'PostgreSQL 18.7 restored from source-independent synthetic recipient and encrypted archive'
fi
