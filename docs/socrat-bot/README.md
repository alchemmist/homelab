# Socrat Bot

Socrat Bot connects the cluster to Telegram: it delivers alert cards to approved subscribers and lets the owner send announcements to people who opted into a topic.

- **In Telegram:** open the bot and use `/start` to select interests. Select **Alerts** to request alert delivery; it requires owner approval. `/unsubscribe` stops alert delivery without revoking that approval.
- **From a cluster service:** use the internal API, not the public Telegram webhook. The [Socrat Bot wiki page and OpenAPI reference](https://wiki.socrat.alchemmist.xyz/platform/socrat-bot/) describes the endpoints and how to call them.
- **To change the bot:** use [services/socrat-bot](../../services/socrat-bot) for code, tests, migrations and OpenAPI. Imported from `alchemmist/socrat-bot@56aacc6950170404027234e583c3e6a3777585e8`. The [release workflow](../../.github/workflows/socrat-bot-release.yml) publishes the tested image. Promote its digest and source SHA together following the [deployment runbook](operations.md).

- [Staged RabbitMQ transport and bot handoff](amqp.md)

## Forum delivery

Production routing lives in `deploy/socrat-bot/values.yaml`. The bot reads one JSON registry from `BOT_DESTINATIONS`. Keeping the template in the Pod spec triggers a rollout on route changes. Kubelet expands two earlier secret-backed variables as numeric IDs; a ConfigMap key reference alone would not expand these. Before first sync provision immutable Secret `socrat-bot-forum-v1` in `socrat-bot`, key `chat-id` (signed decimal chat ID, no newline). `TELEGRAM_OWNER_ID` must be a single positive decimal ID. For a different group provision a new Secret name and recheck all topic IDs and grants. Never commit the group ID. Trust the entire group, not individual topics.

`forum` routes new incident cards to topics only. Existing cards and private mailings keep their original recipients. Fresh admitted critical alerts go to Alerts unless both `urgency=immediate` and `impact_confirmed=true` explicitly qualify them for ASAP. Native n8n failures go silently to Alerts. See [the bounded admission policy](../n8n/bot-publishers.md). Private mailings, Wishlist and Releases do not share these budgets.

Use `/topics`, `/summary` and `/incidents` in a registered topic (append the bot username if necessary). The summary counts delivered open cards, not live cluster health. Telegram menus are scoped to this group. Check the real thread IDs and open state before any registry update; reusing a target changes the audience for named sends.

Before rollout check forum membership, open topics, send/photo rights and the bot's `0029_forum` migration. Verify on the next new incident: correct topic, no owner DM, same message on graph/SPI/Resolved. Existing incidents keep their original addresses. To revert new alerts set `forum.mode: dm`; to also pause pending forum traffic set `forum.paused: true`. Do not downgrade the database or bot. See the [bot handoff](https://github.com/alchemmist/homelab/blob/main/services/socrat-bot/docs/forum-handoff.md).

The native OTel cluster scrape bundle includes `socrat-forum` on `/internal/forum-metrics`. This requires a separate collector configuration rollout, not just Argo reconciliation of the bot. Keep the route out of public ingress. Verify `up{job="socrat-forum"}`, `socrat_forum_queue_age_seconds`, `socrat_forum_failed` and `socrat_forum_failed_images`. Missing series do not mean zero backlog.
