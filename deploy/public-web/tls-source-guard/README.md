# Monori TLS source guard (not deployed)

Default render is empty. The `fixture` profile is confined to namespace
`tls-source-fixture`; the `monori` profile to `monori`. No Argo Application
installs this chart. `enabled` gates admission; `readerEnabled` separately
gates the courier identity, Role and binding. Do not enable the reader before
observing enforcement. This is not a certificate publisher.

Isolated k3s verified an RBAC-authorized operator was denied named create,
patch and delete, while the named issuer could create, patch, delete and
recreate the synthetic Secret. The operator could create and patch its
neighbor. Namespace collection DELETE was denied: when no object/name is
supplied the guard must reject a collection operation that could include the
protected key. This has a namespace cleanup impact. The courier read the exact
object, could not list/watch/read its neighbor or patch it, and lost named GET
after its binding was removed. Fresh fixture removed, VM stopped. Break-glass
rollback requires a platform administrator to remove the binding deliberately;
do not assume Secret owner references or a namespace deletion bypass the guard.

Production API accepted both gates together under **server dry-run only**.
No production grant, IAM change, key read, Certificate write or ACME request.
Live access reviews showed that the CNPG service account also has `create pods`
and `patch deployments` in Monori. Protecting API writes to a Secret does not
establish a confidentiality boundary against a principal that can arrange a
workload mount. No such mount or key access was attempted. Monitoring operator
was denied those two workload permissions. Both operators were denied create
and patch on Certificates and patch on ValidatingAdmissionPolicies in the
sampled checks. These are not exhaustive effective privilege reviews.

Do not treat this guard alone as production key delivery authorization.
Review workload admission and namespace trust (including indirect controllers),
or provision a distinct entrance key in a separately protected namespace.
