#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
for region in home moscow nl; do
  python3 - "${region}" <<'PY' | python3 -m tools.private_api_dns.shadow >"${t}/${region}.conf"
import json, sys, time
regions = ('home', 'moscow', 'nl')
ready = {r: regions.index(r) >= regions.index(sys.argv[1]) for r in regions}
print(json.dumps({w: {'at': int(time.time()), 'ready': ready} for w in ('home', 'nl')}))
PY
done
docker build -q -t socrat-private-dns-test:local tests/fixtures/private-api-dns >/dev/null
docker run --rm --network none -v "${t}:/records:ro" -v "${PWD}/tools/private_api_dns:/app/tools/private_api_dns:ro" -e PYTHONPATH=/app -e PYTHONDONTWRITEBYTECODE=1 -v "${PWD}/tests/fixtures/private-api-dns/trial.sh:/trial.sh:ro" socrat-private-dns-test:local sh /trial.sh
