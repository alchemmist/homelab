#!/usr/bin/env bash
# Hosted runner only: preserve the first failing sweep and bounded diagnostics.
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || exit 2
set -eu
: "${RUNNER_TEMP:?set by the Actions runner}"
command -v dig >/dev/null || { echo "dig is required" >&2; exit 1; }
/usr/bin/python3 -c 'import yaml' || { echo 'System Python requires PyYAML' >&2; exit 1; }
report=$(mktemp)
rc=0
# Private runner-owned directory: root capture cannot strand its PID in sticky /tmp.
work=$(mktemp -d)
trace="${work}/headers"
touch "${trace}" "${trace}.pid"
trap 'rm -f "${trace}" "${trace}.pid" "${report}"; rmdir "${work}"' EXIT
{
  sudo -n bash -c \
    'echo $$ >"$1"; exec tcpdump -p -nn -S -tt -s 96 -l -i any "$2"' \
    capture "${trace}.pid" \
    'tcp port 443 and (host 91.189.82.238
     or host 109.120.141.60)'
} >"${trace}" 2>&1 & cap=$!
for _ in {1..20}; do
  grep -q 'listening on' "${trace}" && break
  sleep .1
done
grep -q 'listening on' "${trace}"
err="${RUNNER_TEMP}/wire-errors"
FULL_WIRE_CORRELATE=1 /usr/bin/python3 -m ci.quality.public_advertised_routes \
  >"${report}" 2>"${err}" || rc=$?
awk '/^dns-wire-miss / && ++n <= 12' "${err}"
grep -E '^catalog-wire-failure ' "${err}" || true
pid=$(cat "${trace}.pid")
sudo kill -INT "${pid}"
rm -f "${trace}.pid"
wait "${cap}" || true
# Emit only TCP summaries for failed probes; do not dump the full trace.
/usr/bin/python3 - "${trace}" "${err}" <<'PY'
import pathlib,re,sys
errors=pathlib.Path(sys.argv[2])
data=pathlib.Path(sys.argv[1]).read_text().splitlines()
text=errors.read_text() if errors.exists() else ''
hits=re.findall(r'peer=([0-9.]+) source=(\d+)', text)
for ip,port in hits:
    for line in data:
        if ip+'.443' in line and re.search(r'\.'+port+r'[: ]',line): print(line)
PY
# Keep only bounded decisions in the log, never headers, bodies or tokens.
jq -e '{direct:.allDirectMatched, target:.sampledTargetMatched,
  https:.https,
  dnsMisses:([.priorityDNS | to_entries[] as $site | $site.value | to_entries[]
    | select(.value == false) | [$site.key,.key]] as $misses
    | . as $r | {count:($misses|length),first:[$misses[:12][] as $k
      | {site:$k[0],nameProtocol:$k[1],before:($r.before|getpath($k)),
         after:($r.after|getpath($k)),decision:($r.cases|getpath($k))}]}),
  priorityDNS:(.priorityDNS|map_values({matched:(map(select(.==true))|length),total:length})),
  advertised:(.cases|map_values(to_entries|group_by(.value)
    |map({key:.[0].value,value:length})|from_entries))}' "${report}"
exit "${rc}"
