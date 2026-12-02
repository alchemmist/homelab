# Monori issuer backend check

This standalone observer reads only public discovery and JWKS, in memory. It
does not call authorization, token, introspection or userinfo endpoints, access
Secrets or exercise a login. From the existing `monori-back` container, run
`python3 -IB -` with `check.py` on stdin after confirming the two Service IPs.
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
