# Socrat Bot: implement RabbitMQ transport v1

Work in `alchemmist/socrat-bot`, not homelab. Implement, test and document this feature, not just a plan. Read the repo rules, current OpenAPI, public API and forum handoff, actual handlers, auth, database migrations, Telegram delivery and Wishlist code first. Homelab owns topology, deployments and producer migration. Do not deploy, change workflows, publish to live RabbitMQ, contact Telegram, change IAM or use production secrets. Keep HTTP working in parallel during migration. No automatic double delivery or cross-transport fallback.

## Transport contract (fixed by the homelab chart)

- Unset/empty `BOT_AMQP_CHANNELS` means completely off, including no broker dependency at startup. Otherwise it is a comma-separated subset of `bot-alerts,bot-failures,bot-spi,bot-wishlist`. Reject unknown or duplicate entries. Only the main bot process runs consumers. No additional CLI or sidecar required. Isolate channel failures, gracefully stop intake and close connections on shutdown. Broker loss must not break Telegram webhooks, HTTP or other channels.
- Per channel read `/run/bot-amqp/<channel>/{RABBITMQ_HOST,RABBITMQ_PORT,RABBITMQ_USERNAME,RABBITMQ_PASSWORD,RABBITMQ_VHOST,RABBITMQ_CA_SHA256,ca.crt}`. Check vhost equals channel, username equals `responder-<channel>`. AMQP 0-9-1, TLS 5671, verify chain, full DNS hostname and SHA256 of projected CA bytes. Reload coherent directory projections on credential or CA rotation; reconnect with jitter, heartbeats and bounded timeouts. Never log secrets, URLs containing credentials, bodies or personal IDs.
- Separate vhost per client. Consume durable `work` with manual ACK and bounded prefetch (start at 1). Producer publishes to direct `events` key `work`. Publish persistent JSON results to direct `responses` key `results` with mandatory delivery, publisher confirms and return handling. No arbitrary reply_to, topology declarations, passive declarations, queue creation, default exchange, management access, DLQ access or direct writes to failures. Operator owns `dead`. Use at most two connections per channel per bot replica. Common is single-node, not a durable system of record.

## Wire format

UTF-8 JSON object, max 256 KiB for commands and results. Require content_type `application/json`, delivery_mode 2, AMQP message_id and correlation_id both equal the command UUID string on commands and terminal results. Commands have exactly these fields (illustrative payload, not a live fixture):

```json
{"v":1,"id":"c845bde7-f0b3-4ba2-9113-1c148eaed7cb","op":"listCards","issued_at":"2026-01-01T00:00:00Z","expires_at":"2026-01-01T00:05:00Z","payload":{"query":{"episode":"example","status":"all"}}}
```

UTC RFC3339 timestamps; expiry strictly after issue, maximum 24 hours, reject future issue beyond 60 seconds of clock skew. Payload contains only the operation's applicable `path`, `query`, `body` objects using existing API field names, never a URL, method, headers or credentials. Reject unknown keys, duplicate JSON keys, malformed types, non-finite numbers and oversized input. Do not reflect raw payloads. Validate against real application schemas. Return a bounded error rather than truncating data.

```json
{"v":1,"id":"c845bde7-f0b3-4ba2-9113-1c148eaed7cb","op":"listCards","ok":true,"status":200,"data":{}}
```

```json
{"v":1,"id":"c845bde7-f0b3-4ba2-9113-1c148eaed7cb","op":"listCards","ok":false,"status":403,"error":{"code":"forbidden"}}
```

`data` is the actual equivalent HTTP JSON response, including receipt, card, episode and action identifiers where applicable. Preserve 202 semantics; command acceptance is not Telegram delivery. Errors use stable safe codes. One logical result per command, duplicate physical deliveries possible. No progress messages on this queue. Uncorrelatable or malformed envelopes go to dead lettering via reject without requeue. For valid envelopes return terminal errors for denied, expired, conflicting or invalid operations. Never run a side effect for these.

## Authorization and behavior

Derive caller only from the fixed channel connection, never payload, headers or AMQP user claims. Bind each to a separate revocable service principal with existing scope, destination, rate, ownership and audit checks. Default deny until configured. No HTTP bearer tokens in messages. Keep existing API token checks intact. Use shared application services, not loopback HTTP or fake privileged users. Enforce these upper bounds even if misconfigured:

- `bot-alerts` and `bot-failures`: `postMessage` only, structured alert only, owner target validated against configured owner. Preserve distinct producer identities, alert fingerprints, active incident addressing, DM exclusions, named forum routing, graphs, Mute, Escalate, Resolved and SPI receipt semantics. No arbitrary chats or broadcasts.
- `bot-spi`: `listCards`, `getCard`, `addCardLink`; `addCardNote` only with an explicit additional grant. Preserve episode lookup, links, notes and correlation, no message send or edit.
- `bot-wishlist`: `wishlistNotify` and `wishlistPair` only. Inspect actual internal routes, preserve signed payload verification, key separation, pairing consent, anti-replay, expiration and privacy. Define exact signed `payload.body` mapping and test vectors in handoff before activation. Never put signing keys in RabbitMQ. If secure parity is impossible, leave that operation denied and document the blocker.

Provide a typed extension point for remaining OpenAPI business operations including named destinations, actions, broadcasts and audience. No grants to the four channels above for extra operations; no generic HTTP proxy. Telegram webhook/Bot API, user login, admin, health, metrics and native upstream interfaces are not AMQP endpoints. Inventory any bot-initiated custom homelab calls that need a separate event contract; do not silently disable them.

## Reliability

- Add additive migrations for a durable transactional inbox and result outbox. Unique `(channel,id)` and immutable canonical command digest; identical redelivery returns the saved result without re-executing (also after expiry, subject to current read authorization). Changed content under the same ID conflicts, never overwrites. Retain deduplication at least seven days and longer than replay eligibility. Bound sensitive result retention. Enforce channel isolation even for identical UUIDs.
- ACK only after durable acceptance with recoverable work or transactional effect + result outbox commit. Recover abandoned leases and pending results after restart. Persist ordered processing per incident; prevent stale firing after resolution. Confirm results before marking published. Republish cached results on duplicate requests after a lost confirmed result. Back off transient application failures with jitter, at most five attempts tracked durably; return terminal error after exhaustion. Broker outages retry transport without repeating effects. Never hot-loop requeues. If storage is unavailable stop intake and reconnect safely. Distinguish poison messages from business failures.
- Telegram cannot guarantee exactly-once. Persist intent before external effects, reuse existing message identifiers and idempotency mechanisms, reconcile uncertain sends or quarantine for review instead of blindly resending. Test crash windows explicitly. No silent loss, no duplicate-send promises.
- Add private low-cardinality metrics for channel availability, intake, denial, duplicate, conflict, attempts, terminal outcomes, pending/oldest outbox, uncertain effects and latency. Sanitize logs. Keep bot health independent of broker availability.

## Acceptance and handoff

Use local isolated RabbitMQ with production-equivalent ACLs, PostgreSQL and fake Telegram. Cover disabled mode, all four channels, TLS failure and rotation, cross-channel denial, wrong properties, bounds, replay, altered duplicate, concurrency, restart before/after ACK or confirmation, returned publish, broker loss, stale alerts, ordering, signed Wishlist parity, forum and HTTP regressions. Run repository CI checks. Provide `docs/amqp-handoff.md` with schema and golden JSON vectors for each allowed operation and error, principal provisioning/revocation, migration and rollback, metric names, tests, image revision and remaining blockers. Report PR and exact cutover prerequisites to the homelab agent. Do not enable production consumers or remove HTTP.
