# Kosm custom domains

Kosm accepts a newly registered apex domain in `service.domain`. The user adds
the TXT challenge at their current DNS provider. After Kosm confirms it, the user
changes the registrar delegation to `ns1.alchemmist.xyz`, `ns2.alchemmist.xyz` and
`ns3.alchemmist.xyz`. They can remove the TXT record from the old provider after
confirmation. The deployment waits for delegation and requests HTTPS through
the existing `letsencrypt-http01` issuer.

## Rollout

The Kosm release publishes API and controller images separately from the Socrat
change. The active application must use images with custom-domain support. The
public authority runs on hosts and is activated through Ansible.

Apply `ansible/playbooks/public-authoritative-dns.yml` to each commissioned writer,
one at a time, using its inventory limit. Activate the changed Corefile using the
existing one-at-a-time CoreDNS maintenance procedure. Verify the existing
`alchemmist.xyz` SOA and Kosm wildcard on UDP and TCP after each writer. The
existing refresh timer fetches the Kosm public domain list over HTTPS and renders
only validated names into the separate CoreDNS auto directory. An unavailable or
invalid feed leaves the existing files in place.

## Acceptance

Use a fresh domain without an existing site or mail configuration. Follow the TXT
instructions and compare the SOA, NS and A answers on every Socrat authority
before changing the registrar delegation. Confirm the parent publishes the Socrat
nameservers. After retrying the deployment, verify the expected application
response with normal public DNS and trusted HTTPS. Verify that an unrelated Kosm
account cannot deploy to the bound hostname or destroy its service.

The first version publishes the HOME web address to customer zones. Its port 80
must handle the cert-manager solver and the port 443 fallback must reach the
native Traefik ingress. Adding other web entrances requires qualifying HTTP-01
and HTTPS routing through each entrance first. The DNS authorities continue
serving zones on all configured sites.

The initial flow manages the website records of new zones. Moving an existing
zone requires preserving its other records and handling any parent DNSSEC DS
before switching delegation. Bindings survive application deletion. Operator
cleanup of a domain requires handing DNS back to its owner before removing the
binding and its zone.
