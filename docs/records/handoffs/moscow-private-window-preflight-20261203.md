# Moscow window preflight: do not hand off public ports

3 December 2026 UTC, inputs `5e4138855`. No production ownership or DNS change.

## Existing private web listener

Forwarded loopback to `traefik-moscow` Service port 443 (Pod port 8443). Used
canonical SNI and system CA verification for the same 36 names as the public
wire witness. Only `alchemmist.xyz` and `www.alchemmist.xyz` passed; the other
34 failed certificate verification. No HTTP request was made to those 34.
On the two trusted names a subsequent GET `/` returned 200 and 38200 bytes on
each (no body equivalence claim). An earlier GET before port-forward readiness
was excluded. Removed the port-forward. This is different from reaching the
current public Moscow relay. Compiling all 11 supported native route adapters
together yielded 12 HTTP routers and 11 services offline; not installed, not
a complete catalog or a TLS source. Do not solve this by opening Secret watches.

## Separate address: continuous transport control (not authenticated VPN)

Disposable Lima k3s v1.36.5, address 192.0.2.44, second address .45 closed.
Replayed the eight rendered Moscow port pairs with echo owners: hostNetwork
legacy and Pod-network hostPort candidate. In both directions deleted the old
Pod, verified release on the wire, then created the new Pod. Independent probes
required owner marker plus matching request nonce. Monotonic gaps are from the
last matching response to the first response from the other owner, not Pod
readiness. Both UDP sockets with a fixed source port stayed open; fresh UDP and
TCP probes opened new sockets. One run, no persistent TCP session measured.

| Transport | Legacy to candidate | Candidate to legacy |
|---|---:|---:|
| Fresh TCP 32083 | 3.02 s | 2.62 s |
| Fresh UDP 32085 | 2.97 s | 2.85 s |
| Fresh UDP 32086 | 2.97 s | 2.75 s |
| Fixed UDP 32085 and 32086 | 2.97 s each | No matching response during >61 s of continued probes after legacy returned |

Verified all eight fresh probes returned to legacy; control IP stayed closed.
Removed fixture namespace/network namespace, stopped VM. This is not a real
Xray handshake or a measurement of DNS/application traffic through encrypted
peers. Do not treat 3 s as a public downtime estimate or 61 s as recovery time.

## Operations checkpoint

SSH to HOME and Moscow and the Socrat API worked. NL and Moscow nodes Ready,
all eight legacy sockets present, no active ACME Challenges. Both watchdog
timers active; Moscow oneshot inactive with last Result=success. Parent and
two child Argo Applications Synced/Healthy with no requested operation. These
are observations, not fences. No verified current public authenticated baseline:
non-interactive sudo for the external witness required authentication. No new
clients were provisioned in this preflight. Previously revoked private-test
clients cannot be used as standing rollback controls. Prepare disposable control
peers and test the actual encrypted fixed-tuple path in isolation before asking
for a live window; creating production clients can itself trigger Xray restart.
