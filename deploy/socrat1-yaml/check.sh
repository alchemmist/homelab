#!/usr/bin/env bash
set -euo pipefail

cd "${HOME}/.cache/homelab-yaml"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
url=https://github.com/alchemmist/homelab.git
if ! awk '/^MemAvailable:/ {available=$2} END {exit (available < 2883584)}' /proc/meminfo; then
    echo 'Skipped: less than 2.75 GiB available'
    exit 0
fi
revision=$(git ls-remote --exit-code "${url}" refs/heads/main | cut -f1)
[[ ${revision} =~ ^[0-9a-f]{40}$ ]]
if [[ -f checked && $(<checked) == "${revision}" ]]; then
    exit 0
fi
if [[ ! -d objects ]]; then
    git init --quiet --bare
fi
git fetch --quiet --no-tags --depth=1 "${url}" refs/heads/main
revision=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
printf 'Checking main %s\n' "${revision}"
status=0
python3 -I "${HOME}/.local/lib/homelab-yaml/check.py" "${revision}" || status=$?
if [[ ${status} != 0 && ${status} != 3 ]]; then
    exit "${status}"
fi
printf '%s\n' "${revision}" > checked.new
mv checked.new checked
exit "${status}"
