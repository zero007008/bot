# Nova Cloudflare Worker migration

This folder is the isolated Cloudflare Worker implementation. The legacy Railway application files remain unchanged.

## Current bindings

- D1: `DB` → `nova-team-db` (existing database; schema is not changed by this project).
- Workers AI: `AI`.
- Static assets: `ASSETS` → `public/`.

## Required Worker secrets before a Telegram webhook can be activated

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_WEBHOOK_SECRET` (a random secret of 1–256 characters)

Owner configuration:

- `NOVA_OWNER_ID` is a non-secret numeric Telegram user ID and is configured in `wrangler.toml` under `[vars]`.
- The configured Owner ID is the same ID used for Master Bot.

Optional variables:

- `BOT_USERNAME`
- `TEAM_APP_URL`
- `AI_MODEL` (defaults to the value in wrangler.toml)

Do not copy Railway secrets into GitHub. Set secrets using Wrangler or the Cloudflare dashboard.\n\nThe repository root `bot.py` is not the Mention Bot entrypoint and contains a hard-coded Telegram credential. Do not deploy that file; if the credential is active, revoke and rotate it with BotFather.

## Important migration boundaries

- This implementation records only users actually observed in Telegram Bot API updates and group join events. It does not claim to enumerate every group member.
- It does not use Telethon, MTProto, a persistent process, or a local SQLite file.
- Do not set the production webhook while the Railway instance is still polling with the same bot token. Test with a separate test bot token first, then obtain explicit cutover approval.
- The existing D1 schema is treated as fixed. Worker SQL maps the existing legacy UI to its actual columns and status values; no table alteration is performed.
- Notion integration, scheduled Annie music, dice-game parity, media bridge routes, and Excel export are not yet ported. They must be implemented and tested before declaring feature parity.

## Local checks

Run `npm test` and `npm run check` from this directory. Deploy only after secrets and test-bot setup are ready.
