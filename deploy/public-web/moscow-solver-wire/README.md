Operator-only TCP/80 path check on the private Moscow controller. Not an ACME
Challenge or a publisher. The solver binary matches the live controller's
configured v1.21.3 tag by digest; it receives only hardcoded non-ACME fixture
values. No Ingress, issuer, Certificate, public listener, watch or RBAC change.
Create policy first, then Pod and Service, then the private CRD once Ready.
Use the client overlay only through the verified private controller Service.
Remove the CRD first and then remove all temporary objects; removing YAML alone
is not cleanup. Do not copy fixture credentials or paths into a real Challenge.

Observed boundary, 2026-12-02: while the Job verified the exact fixture response
on the private controller, a workstation requested the identical HTTP Host and
challenge path using each fixed public IPv4 without following redirects. HOME
returned 404, Moscow returned 301 to the same hostname and path on HTTPS, and
NL timed out. The same solver Pod UID on socrat-4 was Ready on both sides of
the external samples. Do not treat this as DNS propagation, a real Challenge,
a CA rejection or evidence about the destination of the redirect. In particular,
publishing an A record alone cannot make this sampled HTTP listener return the
local solver bytes. Verify the public response with a live presentation before
proceeding to issuance. Never park the multi-port relay just to test port 80.

### Which controller could discover a future Challenge? (2026-12-03 UTC)

The first Deployment lookup in vpn-transit did not find the controller. Its
actual Deployment and ServiceAccount are `traefik-moscow/traefik-moscow`;
`vpn-transit` is the watched CRD namespace, not the controller namespace.
One ready replica had the following provider scopes. Impersonated `can-i watch`
checks against the live API gave the same boundary (no object contents read):

| Namespace | networking Ingress | Traefik IngressRoute | EndpointSlice |
|---|---|---|---|
| blog | yes | no | yes |
| vpn-transit | no | yes | yes |

The current private controller's **native** provider selects class `traefik`
and namespace `blog`, with no public-web label selector. Its **CRD** provider
selects class `traefik-moscow` and `moscow-rehearsal=true` in vpn-transit.
Thus an unlabelled fallback solver Ingress in blog is discoverable in principle;
the same native Ingress in vpn-transit is not. The latter is not converted into
an IngressRoute by adding a label. Conversely the future common replica's
public-web label filter is not a property of the running private controller.

Do not create a Certificate or a class-traefik fixture in blog just to test
that inference: other controllers also consume that class, and a Certificate
can place a real Order. A private native discovery rehearsal needs isolated
controller/backend/Ingress scope, then exact HTTP bytes and withdrawal. The
existing vpn-transit CRD test proves neither native discovery nor CA reachability.
No Challenge, Ingress, ServiceAccount, Role or network policy was changed.

### Native Ingress withdrawal rehearsal — local k3s, 2026-12-03 UTC

On the isolated single-node v1.36.5 cluster, rendered the Moscow controller
and its native `traefik` class/blog watch, with the CRD provider removed, VM
placement, no host ports, and without production network policies. Used a real
v1.16.2 acmesolver with synthetic values and one unlabelled exact-path
`networking.k8s.io/v1` Ingress. Fresh HTTP requests to the controller Pod IP
observed 404 before creation, 200 with the exact fixture response after creation,
and 404 after deleting only the Ingress. In all three phases a neighboring
path and foreign host returned 404 and the separate root route served its nginx
page. The solver Pod remained Ready after withdrawal. The initial attempt hit
a pre-existing cluster role before baseline; it was not counted or overwritten.
The successful run used uniquely named cluster RBAC, removed its resources and
namespaces, and stopped the VM. No ACME, cert-manager-generated Ingress,
production NetworkPolicy, public HTTP listener or certificate lifecycle tested.

Policy follow-up, 2026-12-03 UTC: repeated the native Ingress rehearsal using
Pod clients, the rendered `private-probes` policy and the fixture solver policy
adapted only to the blog namespace and solver Pod selector. Authorized requests
through Traefik observed 404 → exact 200 → 404; root neighbor stayed available,
wrong host/adjacent path stayed 404, and the solver remained Ready. Direct probe
Pod → solver:8089 and unlabelled control Pod → controller:8080 both failed to
connect. On the *same* control Pod adding the probe label yielded the exact
response, then removing it again prevented a fresh connection. This tests a
label selector, not who may assign labels or how quickly existing sessions die.
The first attempt expected curl timeout only; the local CNI rejected the
connection instead (curl 7, no HTTP status). It did not complete the withdrawal
sequence. The complete run checked no connection plus the positive control,
removed temporary RBAC and namespaces and stopped the VM. No external traffic,
real Order or change to production policy.

### Controller-generated HTTP-01 lifecycle — private CA, 3 December 2026 UTC

Installed the repository's cert-manager v1.21.3 chart in the disposable k3s VM.
Used a namespaced fixture Issuer with a verified CA bundle, local Pebble v2.10.3
(commit `5caaab384f267491d407b1ecaf2286cb69078fc4`), a ClusterIP frontend name,
and the Moscow native provider only. No public ACME directory, public name,
production account, real profile, or production Secret involved. Unlike the Pod
policy rehearsal above, the lab CA and cert-manager self-check were not fenced
by the Moscow production NetworkPolicy. Do not combine these as one result.

cert-manager created the Challenge-owned class-traefik Ingress; its controller
owner UID matched the live Challenge. A fresh request returned the exact key
authorization without logging it. The Certificate became Ready, and Challenge,
Ingress, solver Pod and Service disappeared automatically. In the first trial
API cleanup did not immediately imply the expected HTTP 404. The second trial
required an independent fresh wire observation and obtained 404 on the old path.
This was a private first issuance, not trusted public issuance or renewal. The
fixture namespaces, RBAC, IngressClass, cert-manager installation and CRDs were
removed; the lab CA stopped, temporary endpoint key removed, and VM stopped.

### Self-check under the private listener policy — 3 December 2026 UTC

Repeated private CA issuance with the chart's actual `private-probes` ingress
policy and a blog solver policy selecting generated `acme.cert-manager.io/http01-solver=true`
Pods (only Moscow controller to solver TCP/8089). The node could retrieve the
exact presented response via the frontend ClusterIP while cert-manager reported
self-check transport failure for more than 12 seconds. In the **lab only**, an
additive rule admitted the cert-manager controller's namespace AND Pod selector
to the Traefik Pods on TCP/8080. The same Challenge UID progressed to issuance;
the Certificate became Ready. Confirmed Challenge, solver Ingress, Service and
Pod gone and verified a fresh HTTP 404. One earlier trial sampled backend cleanup
too soon; two earlier Issuer submissions failed before admission while webhook
CA injection was pending. No TLS bypass. The CA ran on the VM node: this proves
neither a public CA's reachability nor the packet source after external NAT.
Do not apply the fixture rule to production based on this test. Removed fixture
resources, cert-manager, its two leader leases and temporary endpoint key;
stopped CA and VM. No changes to public DNS, ports, credentials or issuer.

### CA validation is a separate network path — 3 December 2026 UTC

Moved Pebble from the VM node into a separate fixture-ca namespace with a
ClusterIP-only endpoint and verified TLS. Kept the cert-manager controller's
self-check allowance and the solver backend policy. The node got the exact
presented bytes, but a fresh request from the CA Pod could not connect and the
actual ACME Order became **invalid**. Removed the failed fixture Certificate and
waited for its Order and Challenge to disappear. An additive rule allowing only
that CA namespace AND validator Pod selector to Traefik TCP/8080 let a fresh
fixture Certificate for the same name become Ready. The generated solver route
returned the exact response and was withdrawn (fresh 404); solver objects were
removed. This was a **new Order**, not recovery of the invalid one or renewal.
No external CA addresses were inferred: the fixture Pod selector is not a
production allowlist and no public port was exposed. Removed fixture namespaces,
chart/CRDs, RBAC, leader leases and temporary endpoint key; stopped the VM.

### Scheduled private renewal and served leaf rotation — 3 December 2026 UTC

Kept separate lab CA Pod and controller self-check permissions, solver backend
policy and a native TLS Ingress referring to the fixture Certificate's Secret.
Disabled Pebble authorization reuse and selected the 120-second default profile
explicitly. An earlier unpinned-profile run only verified revision 1 during its
210-second observation; Pebble may choose any configured profile when omitted.
No renewal command, Certificate edit, deletion, clock change or Secret read.

Same Certificate UID and generation: revision 1 validity 01:26:19–01:28:18 UTC,
renewal scheduled 01:27:38; revision 2 validity began 01:27:56 UTC. Two distinct
Challenge UIDs and paths returned their exact key authorizations. For each revision,
a fresh Traefik TLS handshake verified the hostname and fixture root and its leaf
SHA-256 matched the owned revision's CertificateRequest. The fingerprints differed.
Both retired challenge paths returned 404 after revision 2. This was a private CA,
not public trust, external DNS, a production renewal or isolated-site acceptance.
Removed test resources, chart/CRDs, leader leases and temporary endpoint key and
root file; stopped VM. No changes to production.
