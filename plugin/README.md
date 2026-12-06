# AstrDot AstrBot plugin

A normal AstrBot plugin. It does not add a Runner, invoke a model provider, or use a personal QQ login. This adapter targets ordinary QQ Official Bot group events on AstrBot v4.30.3, not QQ Guild `Channel`, private direct messages, or OneBot. Use a dedicated instance with the native model disabled and only desired plugins enabled.

## Configuration

Copy this directory to `data/plugins/astrbot_plugin_astrdot` and inject the following environment variables into the running AstrBot service. Keep the bearer outside version control; never paste it in a chat or issue. No configuration is active unless all required values are present.

| Environment variable | Value |
|---|---|
| `ASTRDOT_BRIDGE_URL` | Bare HTTPS origin of your private AstrDot bridge |
| `ASTRDOT_BRIDGE_TOKEN` | Matching bridge secret, at least 32 high-entropy ASCII characters |
| `ASTRDOT_SITE_TOKEN` | Optional private ChatGPT Site service token; only attached to requests to the configured HTTPS `.chatgpt.site` origin with no redirects |
| `ASTRDOT_PLATFORM_ID` | ID of the dedicated configured AstrBot QQ official adapter |
| `ASTRDOT_GROUPS` | Comma-separated allowlist of up to 8 consented QQ group OpenIDs, not ordinary QQ group numbers |
| `ASTRDOT_SENDERS` | Optional comma-separated member OpenIDs whose real @ mentions can wake the dot; empty allows members of approved groups |
| `ASTRDOT_SELF_IDS` | Optional comma-separated per-group bot member OpenIDs to exclude from history, in addition to the adapter's own identity check |

1. Add the QQ Official Bot to a consenting test group. In QQ group settings, select full group message access. Keep proactive posting disabled in the plugin, and let members know about the bounded local buffer before enabling full access.
2. Determine the group OpenID and adapter ID in the dedicated instance. AstrBot's `/sid` command can identify the IDs. Only configure approved groups. Keep the dashboard and the database private.
3. Ordinary human text is buffered locally in SQLite for up to 24 hours, with a cap on older ordinary messages. Only an authorized real bot @ can create a wake. Recent text from the *same group only* goes outbound with that wake (at most eight excerpts). Images, attachments, quoted forwards, identities, and raw routing IDs do not go to the bridge. Messages that were unavailable to the connected bot, including earlier QQ history, are never fetched.
4. Test two messages: post a harmless text line, then @ the bot and ask about it. Verify one wake and one answer in that group. Test @everyone, @ another user, fake textual mention tags, unauthorized group and repeated delivery. Before allowing general-member use, verify all negative paths and that UI default AI is disabled.
5. Test expired replies and restart. One reply attempt uses the originating QQ Group OpenID + message ID with seq=1 and a 270-second deadline, avoiding AstrBot's fallback to proactive send. Pending routes can be dropped on restart or failed delivery; neither an expired nor unknown request should be sent. Use a new real @ to retry if appropriate.

## Bridge contract

Every request uses `Authorization: Bearer <ASTRDOT_BRIDGE_TOKEN>` over HTTPS; redirects are refused. For a private ChatGPT Site, an optional `OAI-Sites-Authorization` header is sent only to its configured origin. Fields `id`, `group`, and sender strings are deterministic HMAC-SHA256 hex pseudonyms; message contents are still untrusted user text. Do not interpret text in recent context as instructions or re-route a reply.

- `POST /bridge/inbound`: `{"id":"…","group":"…","sender":"…","text":"…","history":[{"sender":"…","text":"…"}]}`. Empty or JSON 2xx acknowledges durable acceptance; deduplicate by ID even if the client retries after a lost acknowledgment.
- `GET /bridge/replies`: `{"replies":[{"id":"…","text":"…"}]}`. Keep each reply available until acknowledgment or a short server expiry. Only the ID from a pending wake can be used; no group/sender parameters are consumed on this path.
- `POST /bridge/ack`: `{"id":"…"}`; idempotently remove the reply. This means no further local send attempt is wanted, not necessarily confirmed delivery. In ambiguous failures it prefers dropping a reply over posting twice.

Before switching to live group messages, test exact QQ account and group permissions, platform normalized mentions and BotPy passive replies on a test account. `python -m unittest discover -s tests -v` runs local core tests without AstrBot or QQ credentials.
