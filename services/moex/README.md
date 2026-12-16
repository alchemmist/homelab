# Socrat MOEX quotes (#1027)

The shared HTTPS entrance routes `/quotes/` to the automation namespace. Use a disposable English (US) locale spreadsheet. Confirm `ISNUMBER(A1)` after placing the first formula in A1. Check both strings against the XML. For decimal-comma locales use semicolon separators and replace the decimal point with a comma before VALUE if needed.

```text
=VALUE(IMPORTXML("https://socrat.alchemmist.xyz/quotes/TMOS.xml","/quote/@price"))
=IMPORTXML("https://socrat.alchemmist.xyz/quotes/TMOS.xml","/quote/@name")
=IMPORTXML("https://socrat.alchemmist.xyz/quotes/TMOS.xml","/quote/@board")
```

Only TMOS SBGB SBRB SBCB TGLD TMON SBMX SBGD SBMM EQMX OBLG GOLD LQDT are accepted. Send no account, portfolio or sheet data. Example response:

```xml
<quote ticker="TMOS" board="TQBR" name="TMOS Example Fund" price="5.72" currency="RUB" price_kind="last" quote_date="2026-12-14" quote_time="2026-12-14T22:59:25+03:00" fetched_at="2026-12-14T20:14:27Z"/>
```

ISS public data can be delayed (about 15 minutes observed, not guaranteed). `last` uses LAST even after closing. `quote_time` denotes UPDATETIME in Moscow (+03:00), not execution time. Its date is inferred from SYSTIME, rolling back a day when update time is later than the system clock. Only absent LAST allows `previous_close` (PREVLEGALCLOSEPRICE, PREVDATE, date only). SUR is the ISS ruble code; both board and quote must be ruble-denominated. No FX conversion. Reject prices older than seven days at fetch, including long holidays. `fetched_at` is UTC. Each process shares one fetch per ticker for five minutes; failures return 503 for ten seconds without stale data. Sheets may cache separately. Unknown symbols return 404. `/healthz` is cluster-internal only, not a public ingress route or an ISS check. Monitor a real quote externally. Inspect Deployment logs for upstream failures.

## Release and verification

1. Run `go test -race ./...` here; `MOEX_LIVE=1 go test -count=1 -v ./...` adds all 13 HTTPS checks. The ISS-only trust pool uses [Russian Trusted Root CA](https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt), DER SHA-256 `d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31`. Verify any replacement independently. Never install it globally or bypass verification.
2. Before merge confirm rights to redistribute delayed market data and configure the protected `moex-production` GitHub environment with scoped Harbor `HARBOR_USERNAME` and `HARBOR_PASSWORD` per the [registry runbook](../../docs/platform/harbor/harbor.md). Main publishes `homelab/moex` and records its digest. Supply the separate pull-only `moex-harbor-pull` Secret in automation outside Git.
3. Pin the verified digest in `deploy/moex/values.yaml`. Render with `helm template moex charts/moex -n automation -f deploy/moex/values.yaml`. The root application discovers `deploy/argocd/apps/moex.yaml`. The shared green entrance uses the existing portal DNS and certificate; no new ACME order or public Ingress is needed. The route and egress rule are owned by `shared-entry-private`. Check all four green replicas after config rotation, verify the existing portal and public reader, and leave the blue rollback snapshot untouched. Do not blanket prune historical ConfigMaps.
4. From an approved in-cluster environment check each ticker against [ISS](https://docshub.moex.com/docs/protocols/ISS/developer_guide/reference_principles): compare the active primary stock/shares board in `/iss/securities/TMOS.xml` and that board's `/iss/engines/stock/markets/shares/boards/TQBR/securities/TMOS.xml` name, currency, price and timestamps at matching snapshots. Substitute ticker and resolved board. Independently run `curl -fsS https://socrat.alchemmist.xyz/quotes/TMOS.xml` outside Socrat and test the formulas above. Record results before closing #1027.
5. Roll back by reverting the digest to the last verified release and checking readiness and XML. For first deployment withdraw just the quote route and its egress rule (retain shared DNS and TLS) and retire only the moex Application via reviewed Git revert; its resources finalizer removes its workloads. Never clear the digest as a rollback: automated pruning is off.
