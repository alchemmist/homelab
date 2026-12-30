# Socrat Bot

Socrat Bot connects the cluster to Telegram: it delivers alert cards to approved subscribers and lets the owner send announcements to people who opted into a topic.

- **In Telegram:** open the bot and use `/start` to select interests. Select **Alerts** to request alert delivery; it requires owner approval. `/unsubscribe` stops alert delivery without revoking that approval.
- **From a cluster service:** use the internal API, not the public Telegram webhook. The [Socrat Bot wiki page and OpenAPI reference](https://wiki.socrat.alchemmist.xyz/platform/socrat-bot/) describes the endpoints and how to call them.
- **To change the bot:** its implementation and `openapi.yaml` live in the [Socrat Bot repository](https://github.com/alchemmist/socrat-bot). This homelab repository owns the [deployment and integration runbook](operations.md).

- [Staged RabbitMQ transport and bot handoff](amqp.md)

## Forum delivery

Production routing lives in `deploy/socrat-bot/values.yaml`. The bot reads one JSON registry from `BOT_DESTINATIONS`. Keeping the template in the Pod spec triggers a rollout on route changes. Kubelet expands two earlier secret-backed variables as numeric IDs; a ConfigMap key reference alone would not expand these. Before first sync provision immutable Secret `socrat-bot-forum-v1` in `socrat-bot`, key `chat-id` (signed decimal chat ID, no newline). `TELEGRAM_OWNER_ID` must be a single positive decimal ID. For a different group provision a new Secret name and recheck all topic IDs and grants. Never commit the group ID. Trust the entire group, not individual topics.

`mixed` excludes the owner from new alert DMs without changing approvals or other subscriptions. First matching rule wins: critical goes only to ASAP; then Monori, GPU/LLM and release-related rules; otherwise Infra Events. Socrat News is for explicit named sends, not incident copies. No new producers or grants are provisioned. The existing n8n and SPI API contracts stay unchanged.

Before rollout check forum membership, open topics, send/photo rights and the bot's `0029_forum` migration. Verify on the next new incident: correct topic, no owner DM, same message on graph/SPI/Resolved. Existing incidents keep their original addresses. To revert new alerts set `forum.mode: dm`; to also pause pending forum traffic set `forum.paused: true`. Do not downgrade the database or bot. See the [bot handoff](https://github.com/alchemmist/socrat-bot/blob/main/docs/forum-handoff.md).

The native OTel cluster scrape bundle includes `socrat-forum` on `/internal/forum-metrics`. This requires a separate collector configuration rollout, not just Argo reconciliation of the bot. Keep the route out of public ingress. Verify `up{job="socrat-forum"}`, `socrat_forum_queue_age_seconds`, `socrat_forum_failed` and `socrat_forum_failed_images`. Missing series do not mean zero backlog.
