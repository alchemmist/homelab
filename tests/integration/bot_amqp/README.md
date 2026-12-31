# Four-channel bot rehearsal

Run this test alone, from the homelab root, with trusted local checkouts. Baseline: homelab `ccd969ca5`, socrat-bot `fd2f6d3`, Wishlist `df2ac1b`. Requires Helm, uv with cached packages and Python 3.13, and Docker CLI against a **local Unix socket** (including Podman's compatible socket). Preload `rabbitmq:4-alpine` and `postgres:15` locally; the rehearsal never pulls. Tested with RabbitMQ 4.4.2 and PostgreSQL 15.19. No cloud, Telegram, GitHub, operator or Kubernetes credentials are required.

```sh
(
  set -eu
  umask 077
  export STAGE_BOT=/tmp/soc-reference STAGE_WISHLIST=/tmp/soc-wishlist
  scratch=$(mktemp -d)
  trap 'rm -rf "$scratch"' EXIT
  export UV_PROJECT_ENVIRONMENT="$scratch/env"
  uv sync --offline --frozen --directory "$STAGE_BOT" --python 3.13 --no-dev --no-install-project
  grep -E '^(opentelemetry|pika|prometheus|psycopg-pool|qrcode|Pillow)' \
    "$STAGE_WISHLIST/requirements.txt" > "$scratch/worker.txt"
  python="$scratch/env/bin/python"
  uv pip install --offline --python "$python" -r "$scratch/worker.txt" pytest pyyaml
  "$python" -IB -m pytest -q -s --tb=short tests/integration/bot_amqp
)
```

The shared test process uses the bot lock plus the worker-only dependencies. It clears the application environment, redirects service DNS to random loopback ports in-process without changing TLS hostnames, and intercepts Telegram at HTTPX and PTB. It generates short-lived test trust and credentials, copies configuration into uniquely named containers, runs the bot's Alembic migrations on a new PostgreSQL database and stores all producer ledgers under a private temporary directory. Container cleanup targets only IDs returned by this run. Use a loopback-only process sandbox where available. Do not enable frame logs or pytest local-variable dumps.

The test renders the Common tenant chart and imports the four vhosts' exchanges, queues, bindings, delivery policies and application permissions. It checks all eight users, cross-vhost denials, wrong SAN, confirmed mandatory returns and broker `x-death` for rejected commands and results. The actual producers and bot exchange signed and unsigned v1 messages. Assertions cover publisher HTTP admission, mixed DM/forum routing and exclusion, SPI discovery and edits, lost SPI acknowledgement and idempotent copy receipts, signed pairing and notifications, duplicate replay and a revoked grant. The test shortens two retry deadlines on local ledgers. In the outage phase it switches one active responder to the replacement credentials, verifies a confirmed command is stranded on the old broker, kills that disposable node and brings up an empty one with fresh trust and passwords. The failures ledger must recover the same bytes and UUID; all four bot consumers must reconnect.

This is not a Kubernetes, n8n engine, release-image, operator-policy, storage durability or live delivery test. It does not activate any channel.
