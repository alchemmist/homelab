# Public API

The HTTPS base is `https://bot.socrat.alchemmist.xyz/api/v1`. Use `Authorization: Bearer TOKEN`; never put credentials in URLs. Tokens are opaque random secrets: only a hash, permissions, allowed chats or destinations and expiry are persisted. Revocation works on the next request without waiting for token expiry. An in-flight request is not cancelled. Plain message grants can optionally restrict destination chats. Other scopes are global and should be treated as trusted integrations.

| Route | Required grant |
|---|---|
| POST /messages | messages:send; cards, interactive actions, rich formatting and fan-out additionally require messages:advanced |
| PATCH /messages/{id} | messages:edit |
| GET /cards, /cards/item | cards:read |
| POST /cards/links, /cards/notes | cards:link or cards:note respectively |
| GET /audience | audience:read |
| POST /link-codes | links:issue |
| POST /broadcasts | broadcasts:send |
| GET /actions/{id} | actions:read |

## Manage tokens in the English-language console

1. Open the [token console](https://bot.socrat.alchemmist.xyz/) and sign in with Authentik. Membership in **either** `socrat-bot-admin` or `homelab-owner` is sufficient. There is no Basic password fallback, and client tokens cannot manage grants.
2. Enter **Token name**, **Expires in** and **Permissions**. For plain sends, select only `messages:send`. Without restrictions this allows direct delivery to private chats only. Editing requires its own permission; do not grant it by default.
3. Select **Create token** and copy the secret directly into the consumer’s secret store. The console shows it only once. To rotate, issue a replacement, switch and verify the consumer, then select **Revoke** beside the old token.
4. **Sign out** ends the console session, not the client grants. Sessions last at most five minutes.

In production SPI has `cards:read` and `cards:link`. The two n8n alert workflows each have a separate `messages:send` + `messages:advanced` grant for structured alerts; neither has `messages:edit`.

The legacy `/v1/*` handlers are disabled, including inside the cluster. `/telegram/webhook` still uses Telegram’s webhook secret, not a bearer token, and `/healthz` remains private.


## Named forum targets

The operator configures [destinations and routes](forum-handoff.md). Use a separate grant: e.g. Authentik console **Destinations** `reports.daily`, or authenticated `POST /admin/tokens` with `X-Bot-Admin: 1` and `{"name":"daily","scopes":["messages:send"],"destinations":["reports.daily"]}`. A nonempty allowlist is exclusive, cannot be combined with chats or global scopes, and permits only send plus optional advanced. No implicit wildcard for old tokens. Grant names follow registry changes; revoke before repointing a name.

```http
POST /api/v1/messages HTTP/1.1
Authorization: Bearer TOKEN
Content-Type: application/json

{"destination":"reports.daily","text":"Daily infrastructure report"}
```

Each plain request creates new durable work. For a repeatable, non-interactive card use `messages:advanced` as well and send `{"destination":"reports.daily","card":{"key":"daily-2026-04-20","title":"Daily report"}}`. Optional `images` are the same bounded inline attachments as on alerts. Card keys (1–120 chars) are scoped to the concrete address: resubmitting edits that copy, not a sibling. A remapped destination starts a separate report; do not remap during a report lifecycle. The returned key is opaque. No alerts, buttons, parse mode, raw thread IDs or chat ID with destination. PATCH is private-only. No group fallback. Existing unrestricted advanced grants are trusted to publish incidents via server routes, not to choose a direct topic.

Invalid addressing/unknown grant names: 422; missing permission: 403; removed authorized alias: 409. No eligible recipients: 200 with empty copies. Partial success: 200 with acknowledged pairs only. Total delivery failure: 502; check whether work is pending or stopped before resending. Treat `(chat_id,message_id)` as identity, not chat alone. SPI needs no thread ID.
