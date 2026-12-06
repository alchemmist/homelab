# The `readiness-port` finding on `moscow-direct-owner` is not fixable from chart side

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
python3 -m ci.quality.charts            # 1 readiness-port finding
pytest tests/fast/test_moscow_direct_pair.py # proves "ports" not in c is required
```
