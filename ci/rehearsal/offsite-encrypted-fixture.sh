#!/usr/bin/env bash
# Disposable random bytes only. No positional paths, kubeconfig or production key.
set -euo pipefail
[[ $# == 0 ]] || exit 2
umask 077
tmp=$(mktemp -d); remote=''; sshargs=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5)
cleanup(){
  rm -rf -- "${tmp}"
  if [[ ${remote} =~ ^/var/tmp/offsite-fixture\.[a-zA-Z0-9]{8}$ ]]; then
    cmd="rm -f -- '${remote}/blob.cms'; rmdir -- '${remote}'; test ! -e '${remote}'"
    printf '%s\n' "${cmd}" | ssh "${sshargs[@]}" socrat-4
  fi
}; trap cleanup EXIT
cd "${tmp}"; openssl rand -out sample 65536
openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=disposable-restore-test -keyout key -out cert 2>/dev/null
openssl cms -encrypt -binary -aes-256-gcm -outform DER -in sample -out blob.cms cert
expected=$(shasum -a256 sample|cut -d' ' -f1); rm sample
remote=$(ssh "${sshargs[@]}" socrat-4 'umask 077; mktemp -d /var/tmp/offsite-fixture.XXXXXXXX')
[[ ${remote} =~ ^/var/tmp/offsite-fixture\.[a-zA-Z0-9]{8}$ ]]
scp -q "${sshargs[@]}" blob.cms "socrat-4:${remote}/blob.cms"; rm blob.cms
cmd="test \$(stat -c %a '${remote}/blob.cms') = 600 && cat '${remote}/blob.cms'"
printf '%s\n' "${cmd}" | ssh "${sshargs[@]}" socrat-4 > retrieved.cms
openssl cms -decrypt -binary -inform DER -in retrieved.cms -inkey key -out restored
actual=$(shasum -a256 restored | cut -d" " -f1)
[[ ${actual} == "${expected}" ]]
python3 - <<'PY'
from pathlib import Path
p=Path('retrieved.cms'); data=bytearray(p.read_bytes()); data[len(data)//2]^=1; p.write_bytes(data)
PY
if openssl cms -decrypt -binary -inform DER -in retrieved.cms -inkey key -out /dev/null 2>/dev/null; then exit 1; fi
cd /; cleanup; trap - EXIT
printf '%s\n' 'Offsite synthetic ciphertext restored; tampering rejected; both scratch locations removed.'
