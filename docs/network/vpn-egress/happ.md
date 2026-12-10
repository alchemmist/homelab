# Happ on socrat-3

Install the pinned client and desktop launcher with `ansible/playbooks/socrat-3-happ.yml`, using the main inventory, `ansible/inventory/hosts.yml`.

Import the private Socrat subscription in Happ. Subscription credentials are not stored in this repository.

Use these desktop settings:

- System proxy: enabled.
- TUN: disabled.
- HTTP inbound: enabled, port `10809`.
- SOCKS inbound: port `10808`.
- Connections from LAN: disabled.

These application preferences and the subscription are configured in Happ, not provisioned by the playbook. Firefox uses the desktop system proxy. Applications that ignore system proxy settings need their own proxy configuration.

The playbook installs a `happd` systemd override that removes `CAP_NET_ADMIN` and `CAP_NET_RAW` and enables `NoNewPrivileges`. This prevents the desktop VPN daemon from changing the node's network routes. TUN is intentionally unsupported with this override: the node also runs WireGuard and Kubernetes, which must remain reachable independently of Happ.

Verify local proxy listeners, the browser, and node connectivity after connecting:

```sh
ss -ltn | grep -E '127.0.0.1:10808|127.0.0.1:10809'
curl --max-time 15 --socks5-hostname 127.0.0.1:10808 https://api.ipify.org
ip rule
ping -c 2 10.250.0.1
```

Open ChatGPT in Firefox for the browser check; an HTTP 403 from command-line curl alone does not establish whether the browser can open the site. Check that socrat-3 remains Ready from another cluster node. Do not enable TUN as a connectivity test.

### Cluster web destinations in the shared subscription

`happ-cluster-direct.txt` lists 45 exact destinations from Socrat Ingress and explicit Traefik IngressRoute Host matches. On 2026-12-10 the shared panel setting was updated through the native subscription settings UI. Readback showed routing enabled and the exact expected 95 DirectSites (50 existing plus 45 cluster destinations). The file is the cluster subset, **not** a replacement for the complete setting. The default proxy and server DNS/routing were not changed. Retain the private preimage for rollback; never commit a subscription URL or the full private profile.

Panel readback does not establish delivery or activation. Check the returned subscription routing profile, then verify Wishlist, Monori and the authentication redirect on the affected phone with Happ connected. A refresh alone is not proof of activation.

For the directional NL-to-HOME TCP incident and capture limits, see [the diagnostic record](nl-home-tcp.md).
