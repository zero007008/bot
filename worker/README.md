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


## Automatic bot-group discovery and full scans

- The webhook stores a group automatically when Telegram sends `my_chat_member` after the bot is added, and refreshes its metadata when the bot receives group messages.
- The webhook setup endpoint subscribes to `my_chat_member`; existing groups that predate this webhook may only appear after Telegram delivers a new update from that group.
- `POST /bridge/mtproto-scan/groups` returns active bot-registered groups only after the same timestamped HMAC authentication used by the scan-ingest endpoint.
- Termux scanner reads that list automatically. It does not ask the user to type group usernames or select groups.
- Full participant enumeration still requires the Telethon user account to be a member of each target group and to have access. The Bot API cannot enumerate every member by itself.

## Automatic MTProto scanning (GitHub Actions)

- github_scan.py runs from the public repository's standard GitHub-hosted runner; it does not require a persistent paid server.
- .github/workflows/nova-mtproto-scan.yml checks the D1-backed scan queue every 10 minutes and processes at most one group per run. It also supports manual dispatch.
- A group is queued when Nova first observes the bot being added or re-added. Existing active groups can be seeded into the queue once using the documented D1 insert.
- Queue state is stored in existing bot_settings rows with keys mtproto_scan:<chat_id>; no new D1 table or migration is required.
- Successful scans delete their queue row. Failed scans remain queued with 1h, 6h, then 24h retry backoff.
- The scanner requires repository Actions secrets TG_API_ID, TG_API_HASH, TG_SESSION_STRING, and NOVA_SCAN_SECRET. Never commit these values or print them in logs.
- TG_SESSION_STRING is a Telethon StringSession exported locally from the already-authorized Termux SQLite session. Add it directly to GitHub Actions secrets; never send it in chat.
- The Telegram user account must remain a member of every target group and retain participant visibility. Bot API token rotation does not change the user session.

### One-time local setup

1. Update the local repository and run: python export_telethon_session.py
2. The script writes a private file at ~/.config/nova/github_actions_secrets.txt (mode 0600); it does not print the session.
3. Add the four values from that local file as repository Actions secrets at https://github.com/zero007008/bot/settings/secrets/actions/new:
   - TG_API_ID
   - TG_API_HASH
   - TG_SESSION_STRING
   - NOVA_SCAN_SECRET
4. Do not send the file or any of its values to ChatGPT, Telegram, or a commit. The session string grants access to the Telegram user account.
