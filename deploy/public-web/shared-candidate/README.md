# Shared web graph (closed private Application)

`routes.json` is one file-provider graph for all sites, not three editable site
copies. Regenerate from the native owner charts with the reviewed Argo archive:

```sh
python -m services.public_entry.fleet_candidate --argo-archive "$archive" --serial 1 \
  | jq -S '.sharedDynamicConfig' > routes.json
```

The full output also contains each replica's authoritative zone, node and IP.
Private Moscow staging uses the system trust store for the RustFS self-call
and resolves its canonical hostname to Pod loopback. No fixture CA, API token,
Secret, host port, Service or public DNS publication. Ingress and egress are
denied until separate admission. Strict SNI must refuse every name while
no certificate is installed. Authwall represents the observed route. DNS delegation and port ownership
are separate changes. External Schoolbot is routed but not a managed DNS name.

Separate entrance Certificate pilot: `public-entry-private/entrance-monori`.
The platform owner accepted the existing cluster Secret administrator boundary
for this separate key, not export of application keys. First normal order failed
secondary validation via Moscow. The narrow plain-HTTP Monori route now bridges
only the challenge path to cert-manager solver Pods for this DNS name. Domain
label is cert-manager v1.21.3's decimal Adler-32 of the DNS name; solver still
checks Host and exact token. No key/token or upstream hostname comes from a
client header. From HOME, fixed-address HTTP checks on all three public IPs
returned exact synthetic bytes on the target path, 404 on an adjacent token,
and 404 after removal. From the workstation HOME/Moscow matched, NL timed out.
No forced reissuance: this does not prove a valid CA order or trusted leaf.

First ordinary retry of the separate Monori order became `valid`; revision 1
Ready, expires 2027-03-03T22:59:53Z, scheduled renewal 2027-02-01T22:59:53Z.
Only the never-started private Moscow Pod blocked on the previously absent
Secret was removed; rollout completed with one current Pod on each entrance.
Three node-local clients with system trust received the issued request leaf
(SHA-256 `9558629eebb8082c554ac71dd5cd0fed23f500cc15c15f6f385e5004066a033b`),
401 for anonymous `/api/auth/me`, and enabled + SSO-only from the status API.
This verifies private Monori termination, not public socket or DNS ownership.
