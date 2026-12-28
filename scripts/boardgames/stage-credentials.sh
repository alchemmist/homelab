#!/usr/bin/env bash
set -euo pipefail
umask 077

root=$(mktemp -d "${TMPDIR:-/tmp}/boardgames-stage.XXXXXXXX")
trap 'rm -rf -- "${root}"' EXIT
for role in migrate api; do
  case "${role}" in
    migrate) user=boardgames_migrator ;;
    api) user=boardgames_api ;;
    *) exit 1 ;;
  esac
  dir="${root}/boardgames-${role}-db"
  mkdir "${dir}"
  printf '%s' "${user}" > "${dir}/username"
  openssl rand -hex 32 | tr -d '\n' > "${dir}/password"
  if ! grep -Eq '^[0-9a-f]{64}$' "${dir}/password"; then
    printf '%s\n' 'Invalid password generator output' >&2
    exit 1
  fi
  {
    printf '%s\n' '[boardgames]' 'host=boardgames-stage-rw.boardgames-stage.svc' 'dbname=boardgames'
    printf 'user=%s\npassword=' "${user}"
    cat "${dir}/password"
    printf '\n'
  } > "${dir}/pg_service.conf"
done
trap - EXIT
printf '%s\n' "${root}"
