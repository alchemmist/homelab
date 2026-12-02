# Review-only native Authentik certificate delivery

No Kustomization, Application or live chart selection references these inputs.
Applying the Certificate places a real ACME order. Selecting the worker overlay
introduces a **new private-key reader and durable key storage in Authentik**;
these are distinct approvals, not consequences of a successful Helm render.
Never substitute `authentik-tls` or the OIDC signing key. Do not mount the
candidate in a server, Monori or a probe. No new Secret RBAC is proposed.

cert-manager owns issuance and renewal of the dedicated leaf. Authentik workers
would discover `/certs/authentik-native-serving/{tls.crt,tls.key}`. Upstream
2026.8.6's `authentik/crypto/tasks.py` reads these files separately and updates
its managed keypair by directory name. Do not assume one atomic credential
snapshot, synchronous propagation or deletion on unmount. Before activation:

1. Review the extra issuance for the existing issuer hostname, the HTTP-01
   path, key audience (including the Authentik database and backups), named
   owner for rotation/revocation, and previous Brand certificate binding.
2. Test Secret projection, key rotation and Brand refresh with a disposable
   Authentik worker/database, including a failed or partial import. If atomic
   pair delivery cannot be shown, do not enable this overlay as an automatic
   renewal path. A check of the public certificate alone is not sufficient.
3. Only after separate authorization, verify issuance and native TLS on **each**
   Ready `authentik-server:9443` endpoint, with public hostname, normal trust
   and the expected CertificateRequest leaf. Verify discovery/JWKS from Monori
   before and after. Keep browser routes and `hostAliases` unchanged until
   code-exchange acceptance. No login, linking or token request by default.
4. Roll back the Brand binding first. Verify TLS and metadata before removing
   the worker mount. Track retirement of the imported keypair and the dedicated
   Secret separately: neither unmount nor `prune: false` proves destruction.

**Direct mount is blocked, not an activation recommendation.** A workstation
replay used the release's `certificate_discovery` function and its two real PEM
validators, real disposable ECDSA pairs, a projected-volume-style `..data`
symlink, and a recording stand-in for an existing database row. Stable input
called `save()` with a matching pair. Atomically switching the symlink between
its two file reads called `save()` with certificate and key from different
generations. No real database, production credential or frequency estimate is
implied. Do not select `worker-values.yaml` for rotating credentials. Use this
render as a negative reference; require a validated, immutable, version-named
pair with explicit Brand promotion and rollback before worker integration.
