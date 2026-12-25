#!/usr/bin/env bash
set -euo pipefail

image=golang@sha256:d82c8c8dab5c865232fec0667bc1d1e7796800739ec1cac0c9ba88dd744adeb0
root=$(git rev-parse --show-toplevel)
cd "${root}"
revision=$(git rev-parse HEAD)
printf 'Testing committed MOEX sources at %s on socrat-1\n' "${revision}"
git archive "${revision}:services/moex" -- go.mod '*.go' root.pem |
    ssh -T -o ForwardAgent=no -o BatchMode=yes -o ConnectTimeout=8 socrat-1 "
        set -eu
        if ! awk '/^MemAvailable:/ {available=\$2} END {exit (available < 2883584)}' /proc/meminfo; then
            echo 'Need 2.75 GiB available on socrat-1' >&2
            exit 1
        fi
        exec docker run --rm -i --name homelab-moex-test --network none \
            --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=768m,mode=1777 \
            --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges \
            --cpus 12 --memory 1280m --memory-swap 1280m --pids-limit 384 \
            -e GOMAXPROCS=12 -e GOCACHE=/tmp/cache -e GOTOOLCHAIN=local -e GOPROXY=off \
            ${image} timeout 180 sh -ec '
                cd /tmp
                mkdir src && cd src
                tar -xf -
                go test -race -p 12 ./...
                head -1 /sys/fs/cgroup/cpu.stat
                echo peak_memory_bytes \$(cat /sys/fs/cgroup/memory.peak)
            '
    "
