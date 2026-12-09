# Monori issuer backend check

This standalone observer reads only public discovery and JWKS, in memory. It
does not call authorization, token, introspection or userinfo endpoints, access
Secrets or exercise a login. From the existing `monori-back` container, run
`python3 -IB -` with `check.py` on stdin after confirming the two Kubernetes Service DNS names.
The HOME before/after controls require normal certificate and hostname
validation. The HTTP leg is a measurement of metadata generation, **not** an
approved transport for client secrets, tokens or user data.

Observed from socrat-5: on the native `identity/authentik-server:80` leg,
Host alone produced http:// issuer and JWKS URLs; HTTPS discovery validated
against the configured issuer rejects that response. Keeping Host fixed and
sending `X-Forwarded-Proto: https` reproduced both entire JSON documents from
the trusted HOME controls. A future TLS frontend must set that header itself
after verified TLS termination, not trust a client-supplied forwarding header.
The native Service trusting this header is not client authentication. The
check does not install a listener, supply a certificate or change hostAliases.

## Why a metadata frontend cannot take over the shared hostname

The deployed `/app/server/app/routers/oidc.py` SHA-256 was
`23be86fa0d0940381b4244212f2421551300a9e6c47173c352760115ee9de686`,
matching `alchemmist/monori` commit `6f26bb37f4e73aea5f2b6619c6234bb6c9784a8f`.
The start flow returns the authorization URL to the browser. The finish flow
POSTs an authorization code and PKCE verifier to the discovered token endpoint
with client authentication, then verifies the ID token against JWKS. It does
not fetch userinfo in that path. Current discovery puts all three endpoints
on the issuer hostname. Changing backend hostAliases therefore changes the
token destination as well as discovery/JWKS, but not the browser's route.
Do not enable a whole-host alias to the metadata-only Service or forward real
client secrets over its cleartext metadata hop. Validate the token transport
and browser path separately; a passing discovery checker does not test either.

## Production upstream identity gate

On 2026-12-02 the running Monori backend verified the HOME Service TLS leaf
against the configured issuer hostname. Its SHA-256 matched the leaf in the
current CertificateRequest owned by `identity/authentik-tls`'s Certificate.
For all three Ready `authentik-server` endpoints (socrat-0, socrat-1 and
socrat-5, HTTPS target 9443), the same client trust store rejected the leaf
with verification error 18. Each endpoint presented a different fingerprint;
OpenSSL hostname verification separately rejected the issuer hostname for all
three. Ready endpoint addresses and target Pod UIDs were unchanged across the
sample. Only handshake certificates were collected; no token request or Secret
read. These observations are not trust anchors.

Adding a CA file to the proxy alone is therefore not a remedy for this path:
the backend also needs a verifiable serving identity. Frontend and upstream
names may differ. If a distinct internal upstream name is selected, provision
that DNS SAN on every selected server, use that exact name for upstream TLS
verification, and keep the original public Host for OIDC. Require independent
issuer/trust provenance and renewal on both legs. Do not pin a sampled leaf,
trust a Pod IP as identity, or turn off hostname verification for token traffic.

### Prefer the existing native Service when it can terminate trusted TLS

A proxy is not required just to remove the HOME alias: the existing
`identity/authentik-server` ClusterIP already fronts the three native port-9443
listeners. Run `python3 -IB - --native-https` from the backend using `check.py`
on stdin. It tests that Service on 443 with the original SNI, ordinary trust
and no forwarding header injected by the client. Discovery/JWKS must match the
trusted HOME samples before and after. A Service sample covers one selected
backend per connection: verify all Ready endpoints separately before a switch.
This does not exercise code exchange, user login, renewal or outage survival.

Authentik 2026.8.6's native keypair **generate** action produces a self-signed
keypair, not a CSR for the ready public ACME issuer. Generating one with the
right SAN and selecting it as a Brand web certificate alone will not make it
trusted by unmodified Monori. Use a distinct, managed serving key with approved
issuance, renewal and delivery to the native HTTPS servers, or separately
review narrowly scoped client trust and rotation. Do not select or rotate an
OIDC signing key for this purpose. No Brand API operation is part of the probe.

The metadata-only DNS migration uses `traefik.kube-system.svc.cluster.local` and `authentik-server.identity.svc.cluster.local` for transport; the issuer, HTTP Host and TLS server name remain unchanged. From `monori-back`, both names resolved and TCP connected. The complete discovery/JWKS comparison timed out once and subsequently matched; this is a successful sample, not a latency guarantee. The optional temporary frontend policy permits DNS only to kube-system CoreDNS pods. No real login, token exchange or production OIDC routing change is part of this test.
