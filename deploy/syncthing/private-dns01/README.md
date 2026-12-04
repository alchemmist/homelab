# Numbered private TLS: DNS-01 replacement candidate

Not referenced by Argo or the Knot role yet. Do not mount the staging leaf.
Keep public A records and the live HTTP-01 solver until independent validation.

1. Install a dedicated random HMAC-SHA256 key in the primary's protected key
   include and in the namespaced Issuer's Secret (base64 text inside the
   secret data value). Never add credentials to manifests or CLI arguments.
2. Load the validation child zone on Moscow, retaining the existing parent
   settings. Seed the zone **once**; the dynamic zone must not be overwritten
   by the periodic public-zone renderer. Verify its SOA at ns3 and confirm
   the parent still serves its expected independent address set.
3. On all four parent writers add an NS delegation for `sync-validation`
   to ns3 and two CNAMEs: `_acme-challenge.{0,1}.socrat` to the corresponding
   `node{0,1}.sync-validation.alchemmist.xyz.`. Check every answer using both
   transports. The existing private GUI names and public HTTP-01 A records
   stay in place during this stage. Check the cert-manager resolver view too.
4. Use the staging issuer/certificate first. Check valid Orders and cleansed
   TXT records. Then request a **separate** production leaf for both SANs;
   verify trust, hostname and both live private listeners before switching
   the private certificate lifecycle. Reconcile the owning Ansible role and
   test a subsequent issuance, not just a static Secret copy.
5. Retire only the numbered public A/route/challenge artifacts. Keep the two
   challenge CNAMEs, delegation, private split-DNS and the internal GUI
   Service. A numbered owner with a child CNAME may respond NOERROR/NODATA
   rather than NXDOMAIN: assert absence of A/AAAA, not a specific NXDOMAIN.

The disposable `rehearse.sh` uses the real Knot daemon on loopback with an
independent database, key and zone, not the live daemon. Both exact owners
accept signed TXT changes; wrong owner/type must be rejected. This proves
ACL behavior, not ACME issuance or public DNS delegation. One validation
primary affects issuance availability, not serving an already issued leaf.
