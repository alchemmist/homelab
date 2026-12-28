#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
require_one() {
    local count
    count=$(grep -Ec "$1" "$2")
    [[ ${count} == 1 ]]
}
require_one 'uses: alchemmist/homelab/services/socrat-compute@[0-9a-f]{40}$' ci/compute/qg.yaml
sed 's|uses: alchemmist/homelab/services/socrat-compute@|uses: alchemmist/homelab@|' ci/compute/qg.yaml >"${work}/qg.yaml"
qg generate --root "${work}"
qg validate --root "${work}"
source_file="${work}/.github/workflows/quality-graph-push.yml"
require_one '^  compute-probe:$' "${source_file}"
require_one 'SOCRAT_COMPUTE_TOKEN' "${source_file}"
require_one 'actions/upload-artifact@v7$' "${source_file}"
if grep -Eq 'actions/checkout@|^    environment:|pull_request' "${source_file}"; then exit 1; fi
sed -e 's|uses: alchemmist/homelab@|uses: alchemmist/homelab/services/socrat-compute@|' -e '1d' -e 's/^name: Quality Graph (push)$/name: Socrat Compute probe/' \
    -e '/^  compute-probe:$/a\
    environment: socrat-compute' \
    -e 's|actions/upload-artifact@v7$|actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9|' \
    "${source_file}" >"${work}/probe.yml"
target=.github/workflows/socrat-compute.yml
case ${1:---check} in
    --check) diff -u "${target}" "${work}/probe.yml" ;;
    --write) cp "${work}/probe.yml" "${target}" ;;
    *) exit 2 ;;
esac
