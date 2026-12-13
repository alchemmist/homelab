# Legacy private Moscow ingress rehearsal

Frozen migration fixture. Do not add application namespaces here. New public
replicas use the [common contract](../../deploy/public-web/README.md).

The production Applications now opt into the **private** rehearsal after the
[Moscow NetworkPolicy preflight](../../docs/records/handoffs/moscow-policy-preflight-20261126.md).
Chart defaults remain inactive. The policies have an earlier sync wave than the
Pods; repeat access checks against the actual workloads after reconciliation.
There is deliberately no public mode or DNS cutover switch.

The opt-in render schedules a non-root Traefik in the Pod network on socrat-4.
Only the approved blog namespace is watched for normal Ingress, including its
existing TLS Secret. This is a first test backend, not a restriction on which
public sites can eventually use Moscow. Only labeled Moscow-class CRDs in
`vpn-transit` supply VPN routes; the relay ClusterIP is used for both transports.
Raw TCP/80 is not forwarded. On shared TCP/443 only the exact VPN SNI goes to
the old backend; other HTTPS uses ordinary Ingress. UDP/443 is VPN, not HTTP/3.
No status writes, published IP, NodePort, host socket or external LB.

## Acceptance before activation or public handoff

1. Render the Application with the catalog values file and `rehearsal=true`;
   render `vpn-transit` with `podRehearsal=true`. Check actual memory headroom,
   scheduling, image availability, private connectivity and CNI policy enforcement.
   If either workload is unsafe for the available capacity, do not enable it.
2. Enable both private renders only in a reviewed Git change. From an authorized
   probe Pod in `traefik-moscow` labeled `homelab.alchemmist.xyz/moscow-probe=true`,
   run `python3 check-moscow-private-blog.py` using the
   [private client](../../scripts/check-moscow-private-blog.py) with a trusted CA
   bundle and a 30-second outer timeout. It resolves only the absolute
   `traefik-moscow.traefik-moscow.svc.cluster.local.` name, requires one Service
   CIDR address, and preserves both public blog names for Host and SNI. Pass the
   current Service ClusterIP explicitly only for comparison or rollback; there
   is no automatic IP or public fallback. Check blog content
   and trusted TLS; prove unauthorized Pods cannot use the Service. Keep production
   DNS, the legacy relay and watchdog untouched. Port-forward alone cannot test UDP.
3. Verify real TCP and UDP profile traffic and the observed source identity at NL;
   do not relax ACLs for unexpected Pod egress. No-SNI or ambiguous clients on
   shared ports must move to a dedicated port before the separately fenced handoff.
   A Ready Pod or TLS handshake alone is not acceptance. Record only non-sensitive
   results. Do not run cert issuance against a production hostname for this rehearsal.
4. To retire the rehearsal, explicitly remove only its resources after disabling
   the opt-ins: both child Applications have prune disabled. Verify private
   Roles, bindings, routes, Pods and Services are gone and the legacy owner remains.

See the [dated pre-resize capacity preflight and private client procedure](../../docs/records/handoffs/moscow-private-rehearsal-20261126.md) before enabling the pair.

After the 26 November resize, socrat-4 reported 4015936 Ki RAM, 3360576 Ki
allocatable and two CPUs. Existing requests/limits were 96/288 Mi; projected
overlap is 208/672 Mi. The old capacity hold is superseded, not the required
client, image-pull and policy checks. Before merging the opt-ins, confirm the
original authenticated TCP/UDP path after reboot and CNI enforcement on Moscow.
After sync verify both private Pods and the unchanged public relay, then run
positive and negative checks from same-node and cross-node clients. Stop on a
policy failure; do not publish DNS or hand over public sockets.

Before enabling either production opt-in, use a disposable, non-sensitive test
listener pinned to socrat-4, not the real relay or controller. From permitted
and non-permitted Pods on Moscow and on another node, test the same TCP and UDP
sockets. Require successful application replies in the positive controls, no
replies in the denied controls, and a repeated successful positive control.
Record node placement, policy selectors and outcomes without credentials; remove
the temporary resources. Missing or inconclusive evidence keeps both opt-ins off.

[Live private path results and outstanding VPN gates](../../docs/records/handoffs/moscow-private-path-20261126.md)
