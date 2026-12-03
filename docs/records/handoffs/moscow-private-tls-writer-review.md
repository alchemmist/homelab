# Moscow private TLS: authorization decision before key delivery

**Status: no production grant or publisher.** The disposable certificate switch
is not approval to copy application keys. The existing Moscow Traefik role can
list/watch Secrets in its selected namespaces. Do not extend its namespace set
for TLS delivery. A cert-manager issuance identity is not a delivery identity.

## Metadata-only review (baseline `5363ab2cd`)

34 exact managed source Secret names in 23 namespaces; each matched exactly one
Certificate by namespace and spec.secretName. Read RBAC objects, Certificates
and destination ServiceAccount metadata, not Secrets. The direct-RBAC scanner
initially rejected four roles with null rules. For this descriptive count only,
represented those as empty rule lists in memory; no policy or API object edited.
Per source, 28–30 direct mutation bindings, 24–25 distinct literal subjects;
24 subjects in common (18 ServiceAccounts, five User descriptors, one Group).
Not 24 people, not proof of actual mutations and not a complete access audit.
No observed `traefik-moscow/moscow-tls-delivery` ServiceAccount. Do not convert
these counts, a Ready condition or a matching live leaf into ApprovedScope.

## Proposed first grant, not applied

Use a dedicated `system:serviceaccount:traefik-moscow:moscow-tls-delivery`.
First candidate only: `monori/monori-tls`, SAN `monori.alchemmist.xyz`.
In `monori` bind a Role with only core `secrets`, `verbs: [get]`,
`resourceNames: [monori-tls]` to that account. No list/watch, wildcard,
source mutations, destination Secret API writes or cluster binding. Do not
mount this account's token in the serving container: explicitly project a
short-lived audience-bound token only into the delivery process. Stage a
versioned pair on Pod-local memory-backed storage; only the publisher mounts
it writable. Serving process mounts read-only. Keep API evidence validation
separate; bind an approval to exact Certificate UID, source, full SAN set and
independent current CertificateRequest evidence. Validate key/leaf correspondence
and system-trusted chain before publishing. Private key bytes must never enter
logs, Git or the operator workstation. Deliver nothing until a private runtime
implements these boundaries. This is not a grant for the other 33 sources.

## Decision and rollback

Platform owner must name the trusted administrative/controller boundary for the
source and destination, including who can replace Pods, alter RBAC, Certificates
or admission; review unexpected direct writers or remove their access separately.
If that trust cannot be justified for an application namespace, leave its key in
place; consider separately issued entrance-specific certificates instead. Do not
force issuance to fill evidence gaps. First authorize and test **only Monori**,
with positive named-get and negative list/watch, other-name and cross-namespace
checks; prove source withdrawal and trust failure close the listener for that
SAN on fresh connections while a neighbor remains healthy. Revoke binding,
withdraw served identity, verify on wire, then destroy key-bearing runtime;
RBAC revocation alone cannot revoke cached material. Expand only per reviewed
source. Full-catalog private system trust and public port handoff remain blocked.

## Monori pilot: authorized conditional review, source gate failed

Operator approved the single-source pilot conditional on checking writers and
permissions. No Secret request. On `Socrat`, the current Ready, generation-
matched Certificate had exactly one owned Ready request at its revision with
matching issuer; its requester was the cert-manager service account. This does
not attribute writes to the Secret. Impersonated SubjectAccessReviews for the
proposed delivery account including authenticated, serviceaccounts, and its
namespace group: named GET denied before grant; LIST/WATCH in Monori, other-
name GET there and named blog GET also denied. No Role or binding installed.

Direct RBAC included update on the Monori key for the CNPG and monitoring
operators as well as cert-manager; Fleet, Rancher and Helm component grants
included mutation too. Create-only grants are not evidence of update rights.
These are authorization paths, not evidence that any of them touched the key.
For core Secret writes, explicit matching admission webhook rules included
Rancher's secrets webhook; no validating admission policy with a matching rule
was found. A webhook name does not prove it restricts those principals. No
evidence established an exclusive or reviewed source writer boundary. No key
was read, copied or mounted; no impersonated mutation, production policy change
or ACME action. The prior 2/36 permanent listener observation is unchanged.

Next control to review separately: restrict updates to this named source and
protect the Certificate/request and RBAC/admission policy ownership chain,
with an emergency recovery procedure; or isolate a separately issued entrance
identity from application operators. Test any proposed policy with synthetic
material first. Do not remove cluster-wide CNPG, monitoring, Fleet or Rancher
permissions as a side effect of this pilot. Merely granting the courier a
narrow GET would address the reader gate but not the failed writer gate.
