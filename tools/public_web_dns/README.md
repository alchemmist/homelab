# Managed public web A records

The production timer on socrat-4 runs `publish_round` from the operator account every 30 seconds after the previous run completes. It probes the exact managed cohort using the reviewed anonymous TLS/HTTP contracts, stopping at the first match per name: HOME, Moscow, NL. An unmatched owner retains its last decision. A failed process never replaces the complete decision file. This is a single Moscow vantage point, not nationwide reachability. If the Moscow observer is lost the writers retain cached answers; they cannot make a new decision during that outage.

Each of the four authoritative zone refresh services pulls the same decision over the mesh using a separate restricted read-only SSH key and pinned host key. The allowlist must exactly match the locally configured managed owners. No observation can introduce an IP outside the three fixed sites. NS, mail, fixed hosts, challenge and VPN records are outside this override. Writer refresh and resolver caches introduce delay. The older `priority.py` quorum prototype is not invoked.

Inspect `systemctl status public-web-priority.timer` and the age of `~alchemmist/.local/share/web-priority/sites.json` on Moscow. On each writer inspect the refresh service and `/var/lib/public-web-priority/sites.json`, then query each authority directly. The hosted DNS witness checks agreement across authorities and transports without access to the decision file. Use `verify.py` with the Moscow snapshot on stdin and the managed owner names as arguments to check the selected values themselves. See the [production timing sample](../../docs/records/handoffs/public-web-priority-20261206.md).

Rollback: remove `/var/lib/public-web-priority/enabled` on each writer, start `public-dns-refresh.service` and verify the prior per-authority A answers. The pre-change renderer is retained at `/var/lib/public-web-priority/original.py`. Do not roll back an entire zone snapshot over newer unrelated records.

## Restore the automation with Ansible

Use [`public-web-priority.yml`](../../ansible/playbooks/public-web-priority.yml) on an already provisioned Socrat node. This restores the priority layer, not a bare OS, mesh, SSH access, CoreDNS zone or ingress. The writer needs the normal refresh timer and managed-cohort wrapper first. Moscow needs the existing `alchemmist` account and its SSH authorized-keys file, Python 3.11+ and mesh service on port 2222. Verify a replacement node's host identity out of band and update the trusted operator inventory before connecting. Never disable host key checking.

From `ansible/`, using the project Ansible environment and authenticated inventory:

```sh
ansible-playbook playbooks/public-web-priority.yml --syntax-check
ansible-playbook playbooks/public-web-priority.yml --list-hosts
ansible-playbook playbooks/public-web-priority.yml --ask-become-pass
```

For a single non-Moscow replacement use `--tags writers --limit socrat-1` (substitute the actual writer). The writer play still delegates its read-only grant to Moscow. After a Moscow rebuild, run the **full** play: restoring the selector alone neither repins its host key nor restores all four reader grants. Reader private keys never leave their writer; existing identities, caches and original backups are retained. The grant permits only reading `sites.json`, not a shell or forwarding. When retiring a disk/host, revoke that retired reader's exact public key on Moscow; do not clear `authorized_keys` or revoke other writers.

The play refuses an unexpected renderer or cohort, fetches and validates the whole decision before activation, and applies writers one at a time. If a node fails, stop and inspect its refresh service before retrying. No CoreDNS or network restart is required. After applying, compare all authority answers with the selector snapshot using `verify.py`; a successful systemd job alone does not prove DNS convergence.

## Stage the Kosm sandbox wildcard

`*.apps.socrat` is an optional managed owner. The publisher probes the
reserved Kosm API hostname and a second platform-owned name under the same
suffix on each entrance in the usual order. Both must pass on the same
entrance before the publisher selects it. The wildcard has no static or
self-IP fallback. A writer can emit it only from a valid current or cached
managed decision for the configured cohort. A separate verified snapshot
protects against primary cache corruption. If both snapshots exist but
neither validates, the renderer fails and leaves the previous zone in place.

Before applying the managed inventory with `*.apps.socrat`, configure one-label
SNI routing for the suffix on the eligible entrances. Forward it to the same
sandbox ingress, with a trusted DNS-01 wildcard certificate covering the
suffix. Confirm the API canary gives the expected HTTPS response and a second
hostname, such as the test app, goes to its own route with valid TLS on every
eligible entrance. Test an unrelated hostname as well to confirm the routing
rule is scoped to the sandbox.

Activate the cohort change only after these checks pass. Run the selector
play with `--tags selector` to publish a decision for the new cohort first.
Apply the writer refresh configuration through
[`public-authoritative-dns.yml`](../../ansible/playbooks/public-authoritative-dns.yml),
then run the writer phase of `public-web-priority.yml` to verify the new
cohort and refresh each authority. Use the same reviewed checkout for both
phases.
Verify the wildcard record, a synthesized service name, and a pre-existing
exact name at all authorities. The wildcard must retain its last decision
when every probe fails, and must stay absent if no decision has ever passed.
Existing exact records take precedence over a wildcard answer.
