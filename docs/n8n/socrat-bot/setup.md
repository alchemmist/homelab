# Socrat alerts to Telegram

The [AMQP cutover and recovery procedure](../bot-publishers.md) is staged only. `docs/n8n/socrat-bot/workflow.json` and the SPI mirror describe the same original `Socrat Alerts` workflow after cutover, not a second ingress. HTTP rollback source is `scripts/n8n/rollback/alerts.json`; it uses a dedicated `Socrat bot alerts` Header Auth credential (`Authorization: Bearer …`) at `/api/v1/messages`. Do not import templates unbound or change an active incident's transport.

The dedicated `bot-alerts` publisher sends each `{chat_id, alert}` to the bot with owner `891074228`. The bot renders each card and chooses links, graphs, controls and recipients. Chart and addresses: [operations](../../socrat-bot/operations.md).

Alertmanager receiver `socrat-bot` posts to `https://n8n.socrat.alchemmist.xyz/webhook/socrat-alerts` with `send_resolved: true`. The bot token never goes into Grafana.

A repeat of the same object edits the existing Telegram message. A resolved alert updates that message and removes the mute buttons. The next firing after resolve is a new message.

## Authenticated durable SPI handoff

`CUSTOM.socratAmqpAlertWebhook` uses encrypted `socratAlertIngress`, worker Header Auth and `socratBotPublisher` references. It authenticates and sanitizes the group before parallel admission to SPI and the alert ledger. HTTP 503 requests upstream retry when either fails; independent durable identities absorb repeats. Only the admission count enters execution data. The publisher records and forwards eventual card receipts to SPI. The rollback-only `CUSTOM.socratAlertWebhook` uses the original downstream send and receipt nodes instead.

Grafana contact points and Alertmanager use an independent ingress bearer Secret;
Alertmanager mounts `spi-alert-ingress` via a credentials_file, never inline git data.
The legacy unauthenticated Telegram-only migration switch is OFF. Do not re-enable
it as a permanent workaround. An unauthenticated POST must return HTTP401.

Slow analysis is in the separate active **SPI Incident Triage** workflow. Queue and
publication are not dependent on a successful Telegram API response. GitHub titles,
descriptions and generated comments MUST be English, with `[SPI]` title prefix.
SPI publication is enabled after dry-run verification; the unrelated blog remains
dry-run. Full design, limits, credentials and recovery: `../spi/setup.md`.
