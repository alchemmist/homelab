# n8n native OIDC (Authentik)

Group-scoped native OIDC login for [n8n](https://n8n.socrat.alchemmist.xyz/).
Identity is owned by `scripts/provision-n8n-oidc.py` — a scoped twin of
`provision-openhands-oidc.py`; the iam rails, plan-hash approval and fresh
encrypted identity backup receipt are shared with `spi-queue-oidc.py`.

## Model

- Provider `homelab-n8n`, confidential client `socrat-n8n`,
  per-provider issuer `https://auth.socrat.alchemmist.xyz/application/o/n8n/`.
- Redirect: `https://n8n.socrat.alchemmist.xyz/rest/sso/oidc/callback`. Strict match.
- Scopes: `openid profile email n8n`. Only the n8n provider receives the
  `Socrat n8n instance role` scope mapping (`ROLE_EXPRESSION` in the provisioner).
- Assign `app-n8n-user` for admission and `global:member`. Add `app-n8n-admin`
  for `global:admin`. The admin group alone never admits a user. Keep both
  groups non-superuser. `homelab-owner` retains admission without a role claim.
- Native OIDC creates accounts at first login. SSO disables invitations.
  Check a new administrator after login and sign in again if necessary: the
  first role update can run before the user creation transaction commits.
- Remove admin membership to downgrade at next login. Remove both groups to
  block new non-owner logins. Existing sessions and API keys require separate
  revocation. No account deletion, project grants or owner transfer.
- Before registering a fresh provider, create the two groups and the `n8n`
  scope mapping above in Authentik. The provisioner validates these prerequisites.
- n8n is the fully open-source fork image
  (`ghcr.io/alchemmist/n8n@sha256:0ffba3a2…`), so SSO/OIDC is not license-gated.

## Provisioning / drift repair

Read-only plan (prints `plan_hash`):

```sh
python3 scripts/provision-n8n-oidc.py
```

Apply (fresh backup receipt required, see `identity-backup.py`):

```sh
python3 identity-backup.py --output ~/.config/homelab/n8n-oidc/authentik-before-…aesgcm  # → receipt
cp receipt ~/.config/homelab/n8n-oidc/oidc-backup-receipt.json
python3 scripts/provision-n8n-oidc.py --apply --approve-plan-hash <plan_hash>
```

The script writes the private journal to `~/.config/homelab/n8n-oidc/oidc/client.json`
and delivers credentials to Secret `automation/socrat-authentik-n8n`
(`client-id`, `client-secret`). It never prints the secret.
Existing provider/client drift is a STOP; never a reset or adoption.

## Activation (n8n side)

n8n 1.x does **not** read `N8N_SSO_OIDC_*` environment variables: the OIDC
client config lives in the n8n database (settings key `features.oidc`) and is
owned by the instance owner. Normal path is the owner UI
(Settings -> SSO -> OpenID Connect with the discovery endpoint
`.well-known/openid-configuration`, client ID `socrat-n8n`, client secret from
`kubectl -n automation get secret socrat-authentik-n8n`).

The operator equivalent is scripted:

```sh
python3 scripts/provision-n8n-oidc.py                    # plan
python3 scripts/activate-n8n-oidc.py                     # plan (rows both empty/dirift)
python3 scripts/activate-n8n-oidc.py --apply            # single transaction + private snapshot
kubectl -n automation rollout restart deployment/n8n   # pick up loadOnStartup settings
```

`activate-n8n-oidc.py` refuses a second apply once `features.oidc` exists — the
owner UI owns changes from there. It never prints secrets, snaps both touched
rows to `~/.config/homelab/n8n-oidc/activate/` and encrypts the client secret
with `N8N_ENCRYPTION_KEY` (n8n Cipher/CryptoJS format). Both mains use ordinary DNS and verified TLS for
`auth.socrat.alchemmist.xyz`; do not pin the issuer to a public or private IP.

The stored SSO settings do not describe an operational password fallback.
Both mains mount the chart's guarded native login controller: password login
is denied at handler entry, including for the owner. The HOME Traefik also
has an explicit `POST /rest/login` deny route; the NL controller watches
Ingress in `automation` but only watches CRDs in `argocd`. Do not assume it
loads that deny route, and do not widen its watch solely to emulate HOME.
Preserve the application guard on every main and the native OIDC callback.
`GET /rest/login` is a session lookup, not a password submission.

## Kubernetes wiring

No chart env is needed for OIDC; the values file only documents the recipe and
the credential Secret. `socrat-authentik-n8n` is the operator-visible copy of
provisioner credentials (chart mounts nothing).
