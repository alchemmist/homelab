# Managed public web A records

The production timer on socrat-4 runs `publish_round` from the operator account every 30 seconds after the previous run completes. It probes the exact managed cohort using the reviewed anonymous TLS/HTTP contracts, stopping at the first match per name: HOME, Moscow, NL. An unmatched owner retains its last decision. A failed process never replaces the complete decision file. This is a single Moscow vantage point, not nationwide reachability. If the Moscow observer is lost the writers retain cached answers; they cannot make a new decision during that outage.

Each of the four existing Knot refresh services pulls the same decision over the mesh using a separate restricted read-only SSH key and pinned host key. The allowlist must exactly match the locally configured managed owners. No observation can introduce an IP outside the three fixed sites. NS, mail, fixed hosts, challenge and VPN records are outside this override. Writer refresh and resolver caches introduce delay. The older `priority.py` quorum prototype is not invoked.

Inspect `systemctl status public-web-priority.timer` and the age of `~alchemmist/.local/share/web-priority/sites.json` on Moscow. On each writer inspect the refresh service and `/var/lib/public-web-priority/sites.json`, then query each authority directly. Legacy self-IP acceptance checks expect the old policy and do not verify the new one.

Rollback: remove `/var/lib/public-web-priority/enabled` on each writer, start `public-dns-refresh.service` and verify the prior per-authority A answers. The pre-change renderer is retained at `/var/lib/public-web-priority/original.py`. Do not roll back an entire zone snapshot over newer unrelated records.
