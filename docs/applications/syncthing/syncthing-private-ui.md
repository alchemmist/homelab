# Syncthing browser access

Use **https://sync.socrat.alchemmist.xyz/sync/**. All three public entrances
route to the same Authentik MFA gateway and the existing Syncthing device on
socrat-0. The authorized group is `syncthing-web-admins`. A loopback-only
bridge supplies the upstream GUI credentials after authorization. Neither a
public hostname alias nor an additional device is necessary.

The `syncthing` Argo Application owns the chart. The internal Service
`public-web-syncthing-0` is still required: its name is not a DNS alias.
Keep the device identity, folders, native authentication and peer transport
unchanged when maintaining web access. The separate `private-gateway`
Application still serves other WireGuard vhosts, not Syncthing.

## Verification

Anonymous GUI requests should redirect to Authentik; anonymous REST calls
should return 401. Only the owner can confirm visibility of the existing
device after MFA. The retired `0.socrat` and `1.socrat` web names must have
no public or split-DNS addresses, and must not have a private browser vhost
or a dedicated certificate. Do not reapply the historical Helm bootstrap.
For historical issuance and retirement evidence see the
[ingress record](../../plans/independent-public-ingress.md).
