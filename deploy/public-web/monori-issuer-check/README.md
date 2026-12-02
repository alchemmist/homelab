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
