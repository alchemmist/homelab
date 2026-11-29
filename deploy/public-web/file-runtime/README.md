# Private fixture file runtime

Disabled by default; no Application installs this chart. Enable only in a dedicated
trusted staging namespace named `public-file-fixture-*`, with `disposableFixture=true`, `fixtureSecretName`
and a reviewed entrance `nodeName` and `routeConfigMapName` explicitly supplied. No credentials are created, fetched
through the API, or authorized by RBAC. Missing Secret/key projections prevent
startup. The supplied Secret must contain only disposable `tls.crt` and `tls.key`.
Never point this chart at production keys.

The separately owned ConfigMap's `routes.yaml` must be a reviewed Traefik **HTTP**
dynamic configuration. Keep TLS options/certificates, TCP/UDP routers and secrets
out of it: namespace ConfigMap writers are trusted configuration administrators.
This chart does not compile or approve routes. Preserve explicit priorities,
matching scope and verified backend TLS/SNI. The four-owner compiler admits native
backend authentication only; it rejects any router middleware field. Owners requiring
ordered middleware must remain unpublished until their complete chain is supported;
missing dependencies must block publication, never strip authentication. Do not
supply arbitrary unreviewed configuration or use this as a production gateway.

Only websecure TCP/8443 is bound, behind a ClusterIP. Strict default SNI and
entrypoint TLS are configured independently of public routes. No dashboard,
Kubernetes discovery, host sockets, API token, Secret objects or RBAC grants.
Ingress is limited to labeled probes in the same dedicated fixture namespace; namespace and
label write/exec privileges must be reviewed. NetworkPolicy enforcement is a
prerequisite, not proven by rendering.

Egress is denied, including DNS. Backend access requires a distinct reviewed
NetworkPolicy with validated exact destinations/ports (and DNS only if required).
There are deliberately no arbitrary selector or egress values. Without such a
policy backend requests fail; do not generalize this into an allow-all rule.
No optional egress policies are included in this change.

Offline evidence: Helm renders zero resources by default, rejects enabling without
the disposable acknowledgement, and renders five resources with explicit fixture
references. No live deployment, credentials or traffic tests were performed.
Image availability, material validity, route parity, policy enforcement and actual
TLS/native-auth acceptance remain deployment blockers. Rollback removes this
isolated release and its separately reviewed policies; existing entrances, route
owners, DNS and key sources remain untouched. Retire fixture material separately.
