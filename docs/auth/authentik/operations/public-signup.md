# Public signup: Wishlist and Open WebUI

Link to `https://auth.socrat.alchemmist.xyz/signup`. This is a public enrollment endpoint, not an invitation. Do not bind it to the login page. The worker imports `files/wishlist-signup.yaml` from the Helm chart. The User Write stage assigns `app-wishlist-user`; its stage-binding policy supplies `app-open-webui-user` via the flow plan’s `groups` context before creation. Both groups must already exist. These defaults apply only to new registrations: there is no backfill, global observer role, or direct LiteLLM API grant. Open WebUI access is the ordinary user role and can consume model capacity.

The flow collects an email address but does not verify ownership. Never use that address as proof of identity or automatically link existing app accounts by email. Enrollment creates a new External user; it does not log the user in. Sign in through Wishlist using the normal authentication and MFA flow.

## Username validation

Usernames must match `[a-z][a-z0-9_-]*` in full. For example, `polina-2` is valid; `2polina`, `_polina` and `Polina` are not. The form has no persistent format hint. An invalid edit shows a red outline and a tooltip above the field; correcting the value clears both. This is format feedback, not an availability check. On submission Authentik enforces the format policy and rejects an existing username using its native username prompt.

## Ownership and troubleshooting

- The [signup blueprint](../../../../charts/authentik/files/wishlist-signup.yaml) owns the prompt, server validation and External account creation. Keep `sub_text: ""` explicit: omitting it leaves previously imported help text in the database.
- The [self-service gateway](../../../../charts/password-self-service/files/nginx.conf) redirects both `/signup` and `/signup/` to `/if/flow/socrat-signup/` and loads the [browser validator](../../../../charts/password-self-service/files/signup-validation.js) only on that flow. Keep its format rules in sync with the blueprint.
- If the short URL returns 404 but the native flow loads, check the `password-self-service` Application and its exact ingress paths. If old help text persists, inspect the username field in `GET /api/v3/flows/executor/socrat-signup/`: nonempty `sub_text` means the server still serves the old prompt. Check the `authentik` Application and worker blueprint import rather than clearing browser caches.

## Acceptance

After reconciliation, verify blueprint import status, both signup URL variants, and the absence of a signup link on the login page. With an approved disposable account, check duplicate username rejection, unchanged existing credentials, exact group membership, normal MFA, Wishlist access and denial at other protected apps. Check effective anti-abuse limits before advertising the link. Removing a mounted blueprint does not necessarily remove imported database objects: to suspend enrollment, deny the flow itself, not just the short URL.
