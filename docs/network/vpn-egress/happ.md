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

`happ-cluster-direct.txt` contains proposed exact `DirectSites` entries from Socrat Ingress and explicit Traefik IngressRoute Host matches. This list is not a deployed panel setting. Merge missing entries into the existing routing/onadd profile without replacing existing DirectSites, changing the default proxy, importing another subscription or altering server DNS/routing. Keep a private preimage of the routing setting for rollback. Check the profile returned by the subscription after saving, then refresh it on an affected phone and check Wishlist, Monori and the authentication redirect with Happ enabled. Applying a subscription refresh does not itself prove the client activated the profile.

For the directional NL-to-HOME TCP incident and capture limits, see [the diagnostic record](nl-home-tcp.md).
