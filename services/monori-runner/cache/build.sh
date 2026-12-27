#!/usr/bin/env bash
set -euo pipefail
export PATH=/tools/node/22.24.0/x64/bin:/tools/uv/0.13.13/x86_64:${PATH}
revision=f240aab6e3cedb9df94c8774c1438cc02a6bf572
work=$(mktemp -d)
cd "${work}"
fetch() {
  mkdir -p "$(dirname "${1}")"
  curl -fsS --proto '=https' --retry 3 --connect-timeout 10 --max-time 60 \
    "https://raw.githubusercontent.com/alchemmist/monori/${revision}/${1}" -o "${1}"
  echo "${2}  ${1}" | sha256sum -c -
}
case "${1}" in
npm)
  fetch tools/lint/package.json fcdbd66b4d0360b0347111e28e1946bee3f11e964f14da1c4a427c01860a0e9a
  fetch tools/lint/package-lock.json ebaf636e42cea00369b938c5209c9cd4f3225fc71a6ef995f469c4a2ecf74f2f
  npm ci --prefix tools/lint --ignore-scripts --no-audit --no-fund
  npm ci --prefix tools/lint --ignore-scripts --no-audit --no-fund --offline
  path=.npm/_cacache
  ;;
cargo)
  fetch Cargo.lock 976ecd00a815a5b6e157302a790a3a03a0c3d699029566608504df56af1ef63f
  fetch Cargo.toml de50ef492594f2b599cda3a8c4ded9ea0000efa4898a11886be973abd8a0e44d
  fetch kernel/Cargo.toml 98dbe08e9cdc32aa8585fa4885e856702599193c222a4ebadc98cf35746b34ed
  fetch mfk/bindings/python/Cargo.toml 3b4f10132c7d2de8822017a2c94af180f8e1aeca2c98a053a509fd7fee58c14d
  fetch mfk/bindings/wasm/Cargo.toml 5478afe5cbfdcef2d8eab7d6fce1f8f8672511f19b0ea81a78beab2b4989b9a2
  fetch mfk/cli/Cargo.toml 2ea1d4099ef5cf7d6fd1ac0540377a7912a5524380ca4b7fca940ad3586b16f6
  fetch mfk/tests/Cargo.toml d10caf02e765cfbb894cd086e1b2c9ace1b50f983f04239404793f9a77913bc9
  for d in kernel mfk/bindings/python mfk/bindings/wasm mfk/cli; do
    mkdir -p "${d}/src"
    touch "${d}/src/lib.rs"
  done
  cargo fetch --locked
  cargo fetch --frozen
  path=.cargo/registry
  ;;
uv)
  fetch uv.lock 0d131c2848dbf4d34e8ee217dd330897c8d1822b45cd835f11c9cdd3d2d2ba24
  python3 - <<'PY' > requirements.txt
import tomllib
from pathlib import Path

wanted = set('''bandit iniconfig markdown-it-py mdurl packaging pluggy pygments pytest
pyyaml rich ruff stevedore vulture typing-extensions pydantic pydantic-core
annotated-types typing-inspection dulwich urllib3 coverage pytest-cov'''.split())
for item in tomllib.loads(Path('uv.lock').read_text())['package']:
    if item['name'] in wanted:
        wanted.remove(item['name'])
        hashes = ['--hash=' + w['hash'] for w in item['wheels']]
        print(item['name'] + '==' + item['version'], *hashes)
if wanted:
    raise SystemExit('Missing locked packages')
PY
  for mode in online offline; do
    uv venv --no-python-downloads --python /usr/bin/python3 --clear .venv
    offline=false
    if [[ ${mode} == offline ]]; then offline=true; fi
    UV_OFFLINE=${offline} \
      uv pip install --no-deps --only-binary :all: --require-hashes -r requirements.txt
  done
  path=.cache/uv
  ;;
*) exit 2 ;;
esac
bundle=${work}/seed.tar.zst
tar --exclude=.cargo/registry/src --exclude=.cache/uv/interpreter-v4 \
  -C "${HOME}" -cf - "${path}" | zstd -q -1 -o "${bundle}"
sha=$(sha256sum "${bundle}" | cut -d' ' -f1)
size=$(stat -c %s "${bundle}")
test "${size}" -lt 134217728
install -m 0644 "${bundle}" "/archives/.${sha}.tmp"
mv "/archives/.${sha}.tmp" "/archives/${sha}.tar.zst"
echo "${1} ${sha} ${size}"
