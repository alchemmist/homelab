# Socrat-5 DHCP DNS exception (2 December 2026)

The ens18 DHCP server (172.18.84.1) offered 10.89.87.46 together with three
working upstreams. From this node `.46` consistently returned REFUSED for
`api.github.com` and the public IdP. CoreDNS on this node had forwarded real
queries to it. This explains a recurring failure mode, not the identity of the
upstream selected for any individual past GitHub webhook.

Installed `ansible/playbooks/files/socrat-5-dhcpcd.enter-hook` as root:root
0644 at `/etc/dhcpcd.enter-hook` on socrat-5 only (previously absent), then
`dhcpcd -4 -N ens18`. The node retained its address and three offered upstreams.
Never overwrite an existing hook: review and merge first. No DHCP server change.
Remove this exception after the upstream owner repairs or retires `.46`.

After confirming the other CoreDNS replica was Ready, replaced only the stale
Pod on socrat-5. Its replacement scheduled to socrat-0. Two replicas Ready;
actual forward metrics pointed to 8.8.8.8 and 192.168.0.1 respectively. This
is not an observation of a replacement Pod on socrat-5. Both replicas answered
A on UDP and TCP for GitHub API and the public IdP. The existing pr-agent Pod
resolved both names 20 times each and verified TLS for both; no webhook replay.

Rollback: verify the installed hook still matches the tracked file before
removal, then renew the same interface with `dhcpcd -4 -N ens18`. Inspect
nameservers and address. Existing Pods do not inherit a new resolver file:
if a CoreDNS replica needs replacement, confirm the other is Ready first and
verify both endpoints afterwards. Removing the hook with the old lease can
reintroduce REFUSED. Do not restart the cluster or edit generated resolv.conf.

3 December follow-up: socrat-5's actual `/etc/resolv.conf` still contained
only `.13`, `.45` and `.47`. Both CoreDNS Pods were Ready (socrat-1 and
socrat-0). Two direct metrics reads 60 seconds apart with unchanged process
start times saw 39 NOERROR + 2 NXDOMAIN from 192.168.0.1 and 21 NOERROR +
2 NXDOMAIN from 8.8.8.8. No forwarded REFUSED or SERVFAIL increment, no `.46`
upstream series, no synthetic DNS queries, restarts or webhook replays. These
counters do not name queried hosts or cover cache hits/client-side failures;
they do not establish that the DHCP upstream was repaired.
