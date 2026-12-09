# Managed web DNS cutover and timing — 6 December 2026

After cutover, all 35 managed names selected HOME; all 105 authoritative A answers matched the decision. An isolated Wishlist HTTPS fault selected Moscow and recovery restored HOME, including wire reads from a disposable loopback former DNS authority instance. This was not an outage of the production HOME site.

A separate public A record, `dns-timing-canary.alchemmist.xyz`, exercised the writer and cache path. Approximate seconds from the **scheduled selection change**, as sampled from HOME:

| DNS endpoint | HOME to Moscow | Moscow to HOME |
| --- | ---: | ---: |
| Moscow authority | 18 | 13 |
| HOME authority | 31 | 25 |
| NL authority | 37 | 34 |
| HOME LAN resolver | 112 | 106 |

Authoritative TTL was 60 seconds; the LAN resolver advertised 150. Queries addressed to Cloudflare and Google briefly alternated between old and new answers. These are one client's observations, not resolver guarantees. Add health detection time for a real failure; existing connections do not migrate. The canary returned NXDOMAIN on all three authorities after expiry. All four renderers were restored to the pre-test digest; Wishlist continued to resolve to HOME.
