# The `readiness-port` finding on `moscow-direct-owner` is not fixable from chart side

> Historical record: the `make manifests` gate was removed in 51a1fb2. Counts, findings and commands below predate that removal and are not runnable today; the remaining offline checks are `python -m ci.quality.charts --schema-inventory` and the focused tests named in each note.


`make manifests` reports one `kube-linter-readiness-port` finding:

```
traefik-moscow/moscow-direct-owner (Deployment)
container "direct" does not expose port 443 for the TCPSocket
```

The obvious fix - add a `ports:` entry - is wrong here, and the repository says so
in a test, not in prose.

## What the container actually is

`charts/traefik-moscow/templates/direct-owner.yaml` renders a `hostNetwork`
container that binds **explicit host addresses**, not pod interfaces:

```
--entrypoints.sharedweb.address={{ $ip }}:{{ ternary 443 49543 $public }}/tcp
readinessProbe: {tcpSocket: {host: {{ $ip }}, port: {{ ternary 443 49543 $public }}}
```

`$ip` is `91.189.82.238` for `public`/`parked` and `10.250.0.40` for `mesh`
(line 8). The probe dials that address from inside the host network namespace.

Rendering the deployed target confirms the shape, and it is identical in all three
non-disabled modes:

| `directOwner` | probe | `ports:` in container |
| --- | --- | --- |
| `public` (deployed) | `tcpSocket 91.189.82.238:443` | absent |
| `parked` | `tcpSocket 91.189.82.238:443` | absent |
| `mesh` | `tcpSocket 10.250.0.40:49543` | absent |
| `disabled` | template renders nothing | - |

So the finding is reproducible in every mode, at a different port each time.

## Why adding `ports:` is forbidden, not merely unnecessary

`tests/fast/test_moscow_direct_pair.py` asserts absence twice:

```python
assert "ports" not in container and container["securityContext"][
    "capabilities"
] == {"drop": ["ALL"]}
```

and, for the Helm chart across all three modes at line 103:

```python
for value in ("parked", "mesh", "public"):
    ...
    assert "ports" not in c
```

That is a deliberate invariant covering the deployed config, so
`containerPort: 443` fails CI by design. It is also semantically wrong: a
`containerPort` is informational and is not what occupies the port in
`hostNetwork` mode - the entrypoint arguments do, on a specific host address.
Declaring `443` would advertise a pod port that nothing in the pod owns and that
already belongs to the host's own listener.

**Verified by experiment, not inference.** Temporarily inserting
`ports: [{name: sharedweb, containerPort: 443, protocol: TCP}]` into the template
and re-running both gates gave:

| state | `readiness-port` findings | `test_moscow_direct_pair.py` |
| --- | --- | --- |
| template as shipped | 1 | 3 passed |
| with `ports:` added | **0** | **1 failed** - `assert 'ports' not in c` at line 103 |

The hint does clear the finding, and the test that forbids it fails in the same
breath, so this is a genuine conflict between the lint rule and a repo invariant -
not a fix I declined to make. The template was restored and confirmed
byte-identical to `HEAD` (`cmp` exit 0) and the test passes again.

## The probe is knowingly weak, and that is documented

`docs/network/vpn-egress/watchdog.md:26` already warns about exactly this failure
mode:

> A pod can look ready because a host-network probe sees the native listener:
> readiness alone is not acceptance.

So the trade-off kube-linter is pointing at is real but already accepted, and the
repo's compensating control is external: `moscow-direct-socket-check` dials
`10.250.0.40:49543` with each managed SNI and validates TLS, and
`moscow-direct-pair-check` compares the Helm render against the exercised mesh
shape. Readiness is deliberately not the acceptance test.

## Disposition: accept, do not edit

- Adding `ports:` breaks `test_moscow_direct_pair.py` (two assertions) and
  misdescribes host-network port ownership.
- Removing or retargeting the probe changes the readiness semantics of a deployed
  public ingress controller, which contradicts nothing in tests but does change
  live behaviour and is an owner decision.
- Suppressing the check is not on the table.

The finding is therefore **accepted as-is with a documented reason**: the probe is
intentionally host-address based, container ports are intentionally absent under a
test-enforced invariant, and acceptance is handled by the socket/pair checks
rather than by readiness.

Reproduce (offline):

```sh
python3 -m ci.quality.charts --schema-inventory  # historical finding, gate removed in 51a1fb2
pytest tests/fast/test_moscow_direct_pair.py # proves "ports" not in c is required
```

## The companion `no-liveness-probe` is not fixable either

`make manifests` also reports one `kube-linter-no-liveness-probe` on the same
container. It looks like the cheap win in this file: the sibling `traefik-moscow`
controller in the *same chart* already probes `/ping` on its `health` port, so the
ping handler is evidently present in the pinned image
(`rancher/mirrored-library-traefik@sha256:aa942a…`, Traefik 3.7.19). I built and
ran the three candidate fixes against that image and the deployed arg set
(`providers.file.directory=/entry`, three entrypoints, `hostNetwork`, read-only
root) instead of reasoning about them. All three are net-zero or worse.

| liveness shape | measured result |
| --- | --- |
| `httpGet /ping` on the already-bound loopback entrypoint `websecure` (`127.0.0.1:49544`) | `wget 127.0.0.1:49544/ping` returns `OK` only when Traefik runs with `--ping` pointed at `websecure`, which the deployed gate does **not** pass: `tools/watchdog/direct-gate/main.c` builds a fixed argument list (line 83), rejects any extra argument (lines 98-106) and clears the environment before `execv` (lines 139, 162), so the ping handler is never enabled and `httpGet /ping` fails every check and restarts the single-replica container. Net-zero even at the linter level: it clears `no-liveness-probe` and adds one `liveness-port`: 752 → **752**, and declaring `containerPort: 49544` is barred by the same `test_moscow_direct_pair.py` invariant quoted above |
| native exec probe `traefik healthcheck` | exits 1 unless `--ping` is enabled; enabling `--ping` on `websecure` does **not** green the exec probe, because it dials the `traefik` entrypoint, not the one you pointed `--ping.entrypoint` at |
| `--ping=true` alone (default `traefik` entrypoint) | greens the exec probe but opens an extra `:8080` **host** listener (`wget 127.0.0.1:8080/ping` → `OK`) — a new attack surface on a public ingress node the chart deliberately does not open |

So the finding cannot be closed without either swapping one kube-linter finding
for another (and breaking the `ports`-absent invariant), or adding a host listener
the chart intentionally keeps shut.

The liveness question is also already answered outside the pod, by checks
stronger than an in-process `/ping` — but they answer a *different* question.
`tools/watchdog/runtime/direct_sockets.py` grants ownership only when it sees
**exactly one** `SANDBOX_READY` `moscow-direct-owner` pod, and
`tools/watchdog/runtime/relay.py` refuses to release the CNI permit while any
direct sandbox "remains eligible to bind". Both look only at pod state, label
and namespace, never at Traefik's own health or at its routed backends: they
verify owner identity and exclusivity (the pair contract and the owner permit),
not data-path liveness. No inspected check gates ownership or permit release on
routed-backend health, so neither catches a half-live Traefik that answers
`/ping` while its backends are down. That is a gap the chart leaves open, not a
signal the liveness probe would add: an in-process probe would only restart the
container, not restore a backend. A liveness probe would only add restart
pressure to a single-replica `hostNetwork` Deployment that owns public ports on
`socrat-4`, where one needless restart drops every socket on the node.

Disposition, same as readiness: **accept, do not edit, do not suppress.**
Reproduce the net-zero claim offline: add `livenessProbe.httpGet` `/ping` on
`49544`, then `python3 -m ci.quality.charts` reports `no-liveness-probe: 0`,
`liveness-port: 1`, total still 752.
