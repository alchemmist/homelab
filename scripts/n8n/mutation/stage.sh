#!/bin/bash
set -euo pipefail
export PATH=/tools:/rust/bin:/usr/bin HOME=/work CARGO_HOME=/work/cargo RUSTUP_HOME=/rustup CARGO_BUILD_JOBS=1 UV_PYTHON=3.12 UV_HTTP_TIMEOUT=180 RAYON_NUM_THREADS=1 RUNNER_ENVIRONMENT=self-hosted
cd /work
TMPDIR=$(mktemp -d /work/stage.XXXXXXXXXX)
export TMPDIR
trap 'rm -rf -- "$TMPDIR"' EXIT
rm -rf repo
mkdir repo
cd repo
git init -q
git fetch --no-tags --depth=1 https://github.com/alchemmist/monori.git "$1"
git checkout -q --detach "$1"
if [[ $2 == front ]]; then
    make mfk-web
    (cd web && npm install --no-audit --no-fund)
    make m-front MUTATION_THRESHOLD=0
else
    uv sync --locked --group mutation
    make m-back MUTATION_JOBS=1 MUTATION_THRESHOLD=0
fi
node scripts/sweep-report.mjs "$2" "$1"
