#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
t=$(mktemp -d); proxy=''
cleanup() { if [[ -n ${proxy} ]]; then docker rm -f "${proxy}" >/dev/null || true; fi; rm -rf "${t}"; }
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=kubernetes.default.svc \
  -addext subjectAltName=DNS:kubernetes.default.svc -keyout "${t}/key" -out "${t}/cert" 2>/dev/null
cat "${t}/cert" "${t}/key" >"${t}/pem"
sed -e '/^global$/a\
    stats socket 127.0.0.1:17999 level user\
' -e 's@/etc/private-api/cluster-ca.pem@/trial/cert@g;s@/etc/private-api/readyz-client.pem@/trial/pem@g' \
  -e 's/10\.250\.0\.1:6443/127.0.0.1:18000/;s/10\.250\.0\.40:16443/127.0.0.1:18001/;s/10\.250\.0\.2:16443/127.0.0.1:18002/' \
  ansible/templates/private-kubernetes-api-host-selector.cfg.j2 >"${t}/cfg"
cp tests/fixtures/private-api/selector_trial.py "${t}/"
owner_uid=$(id -u)
owner_gid=$(id -g)
args=(--user "${owner_uid}:${owner_gid}" -v "${t}:/trial:ro")
proxy=$(docker run -d --network none "${args[@]}" --entrypoint haproxy haproxy:3.2-alpine -db -f /trial/cfg)
docker run --rm --network "container:${proxy}" "${args[@]}" python:3.13-alpine python -B /trial/selector_trial.py
