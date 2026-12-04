#!/usr/bin/env bash
# Disposable random bytes only. No positional paths, kubeconfig or production key.
set -euo pipefail
[[ $# == 0 ]] || exit 2
umask 077
tmp=$(mktemp -d); remote=''
sshargs=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5)
trap 'rm -rf -- "${tmp}"' EXIT
cd "${tmp}"; openssl rand -out sample 65536
openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=disposable-restore-test -keyout key -out cert 2>/dev/null
openssl cms -encrypt -binary -aes-256-gcm -outform DER -in sample -out blob.cms cert
expected=$(shasum -a 256 sample | cut -d' ' -f1); rm sample
remote=$(ssh "${sshargs[@]}" socrat-4 'umask 077; mktemp -d /var/tmp/offsite-fixture.XXXXXXXX')
[[ ${remote} =~ ^/var/tmp/offsite-fixture\.[a-zA-Z0-9]{8}$ ]]
# The wipe script reads the validated path as its only argument.
wipe=$(cat <<'SH'
set -e
rm -f -- "$1/blob.cms"
rmdir -- "$1"
test ! -e "$1"
SH
)
wipe_cmd=$(python3 -c 'import shlex,sys; print(shlex.join(sys.argv[1:]))' bash -c "${wipe}" bash "${remote}")
trap 'rm -rf -- "${tmp}"; ssh "${sshargs[@]}" socrat-4 "${wipe_cmd}"' EXIT
scp -q "${sshargs[@]}" blob.cms "socrat-4:${remote}/blob.cms"; rm blob.cms
fetch=$(cat <<'SH'
set -e
m=$(stat -c %a "$1/blob.cms")
test "$m" = 600
cat "$1/blob.cms"
SH
)
fetch_cmd=$(python3 -c 'import shlex,sys; print(shlex.join(sys.argv[1:]))' bash -c "${fetch}" bash "${remote}")
ssh -T "${sshargs[@]}" socrat-4 "${fetch_cmd}" > retrieved.cms
openssl cms -decrypt -binary -inform DER -in retrieved.cms -inkey key -out restored
actual=$(shasum -a 256 restored | cut -d' ' -f1)
[[ ${actual} == "${expected}" ]]
python3 - <<'PY'
from pathlib import Path
p=Path('retrieved.cms'); data=bytearray(p.read_bytes()); data[len(data)//2]^=1; p.write_bytes(data)
PY
if openssl cms -decrypt -binary -inform DER -in retrieved.cms -inkey key -out /dev/null 2>/dev/null; then exit 1; fi
printf '%s\n' 'Offsite synthetic ciphertext restored; tampering rejected; both scratch locations removed.'
cd /
