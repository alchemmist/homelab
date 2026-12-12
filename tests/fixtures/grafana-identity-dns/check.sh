#!/usr/bin/env bash
set -euo pipefail
dir=$(dirname "${0}")
cd "${dir}"
bin=${COREDNS:-coredns}
tmp=$(mktemp -d)
pids=()
cleanup() {
    for pid in "${pids[@]}"; do
        kill "${pid}" 2>/dev/null || true
        wait "${pid}" 2>/dev/null || true
    done
    rm -rf "${tmp}"
}
trap cleanup EXIT
for name in upstream scoped; do
    "${bin}" -conf "${name}.Corefile" >"${tmp}/${name}.log" 2>&1 &
    pids+=("$!")
done
query() {
    dig +time=1 +tries=1 +noall +answer @127.0.0.1 -p "${1}" "${2}." A | awk '{print $1, $4, $5}'
}
for _ in {1..20}; do
    set +e
    answer=$(query 31554 unrelated.example.test)
    status=$?
    set -e
    if ((status != 0)); then
        sleep .1
        continue
    fi
    [[ ${answer} == 'unrelated.example.test. A 192.0.2.11' ]] && break
    sleep .1
done
for pid in "${pids[@]}"; do kill -0 "${pid}"; done
for port in 31553 31554 31553; do
    expected=192.0.2.10
    [[ ${port} == 31554 ]] && expected=192.0.2.20
    answer=$(query "${port}" auth.example.test)
    [[ ${answer} == "auth.example.test. A ${expected}" ]]
    answer=$(query "${port}" unrelated.example.test)
    [[ ${answer} == 'unrelated.example.test. A 192.0.2.11' ]]
done
