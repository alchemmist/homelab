# Independent ingress: first-canary dry-run sequence

Scope: offline review for PR #797. This is an operator review worksheet, not authorization to execute a rollout. No operational procedure was executed to produce it. Follow [operational boundaries](../platform/operational-boundaries.md) and PR 2/PR 3 of the [ingress plan](../plans/independent-public-ingress.md) for the authoritative port-transfer and recovery sequence.

Use the existing `ci.quality.public_canary_report` evidence classes; do not introduce another readiness gate. Its inputs are **synthetic only**, references are not validated, and even a fully populated fixture yields only `rehearsal-only`; the CLI deliberately exits nonzero and never establishes publication authorization or live readiness. Missing evidence is blocked, not inferred from historical Healthy or green HTTPS.

## 1. Freeze scope and assemble evidence (offline)

Record the reviewed Git revision, operator, reviewer, UTC time, proposed exact canary hostname, affected owners, expected responses and rollback revision. Keep credentials and private receipts outside Git. Distinguish a new disposable test hostname from the first existing application name; neither permits bulk publication.

Commands below are offline when supplied with already captured, sanitized inputs:

```sh
unset PYTHONPATH
uv run --offline python -m pytest tests/fast/test_public_canary_report.py
uv run --offline python -m ci.quality.public_route_gate < ingress-snapshot.json
uv run --offline python -m ci.quality.public_dns_single_name home SERIAL SHA256
uv run --offline python -m ci.quality.public_dns_single_name nl SERIAL SHA256
uv run --offline python -m ci.quality.public_dns_single_name moscow SERIAL SHA256
uv run --offline python -m ci.quality.public_canary_report synthetic-evidence.json
```

`SERIAL` and `SHA256` must come from the same previously approved reading of each site's entire zone file. The single-name command defaults to `www`; it compares the full known renderer and checks preservation of other lines. It does not allocate a serial, publish, reload DNS or authorize a change. Unknown content means stop and review, not replace the digest. The route gate audits supplied Ingress selection, not live adoption; keep snapshot provenance and full scope, not a cherry-picked canary object.

For `synthetic-evidence.json`, use `synthetic: true` and the four records `rehearsal`, `git`, `adoption`, `actual_outage`, each with `status` and a nonempty `evidence` reference. Use `blocked` for absent records. Never label fabricated outage or adoption observations as production evidence.

## 2. Review in order; stop at the first unmet prerequisite

| Existing evidence class | Required review and evidence | Stop / recovery decision |
| --- | --- | --- |
| rehearsal | Render the same catalog, routes and RBAC for all three replicas. Retain isolated listener tests, unknown-SNI/Host refusal, neighboring-route preservation and withdrawal/restoration results. Review TLS issuance binding and independent authorization of writers for each exact key source. | A synthetic TLS marker is not a working VPN payload test. No production key GET, transfer or forced issuance to fill a gap. Unreviewed writers or profiles block activation. |
| git | Pin forward and rollback revisions, exact owner Applications and parent reconciliation behavior. Review rendered rollback with public Traefik absent and transit restored to hostNetwork. Preserve existing DNS RRsets, timers, images and watchdog policy references. | No blanket sync. If tracked revision, parent behavior, image availability or rollback ownership is uncertain, leave current owners unchanged. |
| adoption | Separately approved future read-only observations must bind live UID/generation/resourceVersion, route selection, socket owner and configuration hashes to the reviewed revision. Compare anonymous expected application responses and certificate evidence. | A matching public certificate or 200 does not locate TLS termination. Existing Moscow relay observations show NL dependence. Drift, partial bind, stale issuance or missing ownership evidence blocks publication. |
| actual_outage | A separately approved maintenance experiment must demonstrate the canary path without the other public entrances, preserving backend reachability and authorization. Define fault scope, recovery owner and abort threshold before starting. | Loopback tests and TLS resumption correlations are not an outage. No fault injection is authorized here; without approved evidence, this class remains blocked. |

## 3. Future observation commands are access-gated, not offline checks

After separate approval, existing commands can collect bounded evidence: `python -m ci.quality.public_dns_snapshot` for authoritative UDP/TCP A and AAAA; `python -m ci.quality.public_advertised_routes` for DNS before/after plus inventory-pinned HTTPS; `python -m ci.quality.public_issued_leaf www` for current issuance linkage. These contact live infrastructure; do not run them during this dry run. Confirm their current scope before use. The blog's historical missing revision/CertificateRequest is a blocker to issuance linkage, not permission to force renewal.

Require each authority's own A and confirmed empty AAAA, not merely successful advertised paths. Record vantage point and timeouts independently: HOME success does not erase NL failures from another source. These tools do not prove registrar delegation, CA reachability, local termination, renewal or survival of two lost sites.

## 4. Approval envelope before any first canary

Named owners must approve: application response contract; DNS/registrar changes and TTL exposure; certificate issuance and exact source writer trust; Moscow port ownership and watchdog fencing; retained VPN profile compatibility with successful TCP/UDP payloads; outage scope; recovery staffing and observation duration. Read-only cluster access does not grant SSH, sudo, Secret access or mutation rights. External Schoolbot DNS remains owner-controlled and outside this change; socrat-bot's pinned webhook IP requires separate delivery acceptance. Neither is silently covered by DNS success.

Only after approval may the PR 2 port-transfer sequence be scheduled. It requires fencing the two child Applications through Git while leaving the parent active and verifying its reconciliation, fencing native fallback, confirming all specified TCP/UDP sockets free, then a complete bind. Do not attempt simultaneous owners. An incomplete bind or VPN regression requires the documented fenced port rollback, not a retry loop.

PR 3 then requires a separate test name pinned exclusively to Moscow at every authority and independent resolver, no AAAA/CNAME or automatic failover, before a new HTTP-01 order. Evidence must show the real CA reaching Moscow, Ready issuance, ordinary trusted HTTPS, negative-route refusal and a test backend path excluding NL. Existing application-name DNS changes remain blocked until that acceptance and retained VPN tests pass.

## 5. Abort, rollback and expansion hold

Before publication, any failure means stop with current public state untouched. After test-name publication, failure means withdraw that test record; do not touch working names. After an existing name is moved, restore its saved RRset with the approved serial procedure and verify every authority over UDP/TCP. Preserve the previous working entrance throughout TTL exposure.

VPN regression or failed ownership acceptance additionally requires PR 2 step 6: keep reconciliation and fallback fenced, remove the new public listener, verify all transferred sockets free, restore the saved hostNetwork transit, verify TCP/UDP profiles and socket ownership, then resume only the rollback Git revision and original watchdog policy. If cluster access is lost, native fallback requires its existing recovery authorization and competing-owner fencing; do not improvise.

Record unresolved cached-client exposure: DNS rollback is not instantaneous, and clients still reaching Moscow may need NL routes until TTL expires. Hold expansion for at least the plan's full day of observation after first publication. No green synthetic report, successful bind, or single vantage point waives blockers or proves independent public ingress readiness.
