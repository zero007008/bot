# Nova — Telegram Group Assistant

Nova is the Telegram group assistant and Mini App backend in this repository.

## Features

- `/start`, `/help`, `/status`, `/setgroup`
- Nova AI chat: `/ask` and private-chat text; in groups, mention Nova or reply to her message
- Notion integration: `/notion`, `/publish`, `/save`
- Group operations: `/broadcast`, `/all`, `/members`, `/syncmembers`
- Activity tracking and optional Notion auto-save: `/activity`, `/autosave on|off`
- Group games and interaction: `/dice`, `/roll`, `/close`, `/poll`
- Music requests and scheduled music: `/song`
- MTProto account management: `/mtlogin`, `/mtcode`, `/mt2fa`, `/mtstatus`
- Team Dashboard and role management through the Cloudflare Worker

## Full member scan

The `/all` and `/syncmembers` commands use Telethon (Telegram MTProto) with an authorized Telegram user session to enumerate group participants. This is different from the Bot API, which cannot return a complete group member list.

Requirements:
- The Telegram user account used for MTProto must already be a member of the target group.
- Configure `TG_API_ID` and `TG_API_HASH`.
- Complete the `/mtlogin` flow and verify with `/mtstatus`.
- Respect Telegram rate limits and FloodWait responses. The scan excludes bot and deleted accounts.

## Run locally or on a persistent Python host

Install dependencies and run:

```bash
pip install -r requirements.txt
python main.py
```

The Python bot currently uses Telegram long polling. Its SQLite database and Telethon session are stored at `DB_PATH` and `TG_SESSION_PATH`. Both locations must be on durable storage if the service is expected to retain data and the MTProto login across restarts.

**Do not deploy this polling process with the same bot token while that token still has a webhook registered on the Cloudflare Worker.** Telegram allows only one update delivery method per bot token. Before cutover, choose either Python polling or the Cloudflare webhook and deliberately configure the Worker and bot together.

## Cloudflare Worker

The `worker/` directory contains the Cloudflare Worker for the Team Dashboard, Telegram webhook, Workers AI, and D1-backed team data. The deployed Worker URL is currently:

`https://nova-team.yoko80415.workers.dev`

The Worker stores Bot API-observed group members and authenticated Telethon scan results. Run `termux_scan.py` from Termux to log in with your Telegram user account, enumerate group participants, and send signed batches to `/bridge/mtproto-scan`. The dashboard then reads those members from D1. The scan uses a separate HMAC secret (`NOVA_SCAN_SECRET`) and does not start the Telegram Bot API polling process.

## Termux full member scan (without starting bot polling)

This is the recommended Android workflow when the Cloudflare Worker is already using the bot webhook. It runs only the Telethon user client; it does not start `main.py` and does not interfere with the webhook.

1. Install Python in Termux and run `python -m pip install telethon httpx`.
2. Set `TG_API_ID` and `TG_API_HASH` from your Telegram API application, or enter them when prompted.
3. In Cloudflare Worker secrets, set `NOVA_SCAN_SECRET` to a random value of at least 32 characters. Enter the same value only when the script prompts; never commit it.
4. Run `python termux_scan.py`. It automatically retrieves every active group registered by the Nova Bot and scans all groups the Telethon user account can access. Use `python termux_scan.py --list-groups` only to inspect group access.
5. Complete the Telegram phone/code/2FA prompts locally in Termux. The session is saved under `~/.config/nova/telethon_user.session`.
6. The script sends signed batches of up to 100 members to Nova D1. The Dashboard member list/count then includes Telethon scan records.

The Telegram user account must also belong to each bot-registered group and have permission to view its members. The script reads the bot's group list from Cloudflare D1; no group username or manual selection is required. Groups that the user account cannot access are reported as skipped. Respect Telegram FloodWait; if a scan is interrupted, rerun it. Do not share the local session file or `NOVA_SCAN_SECRET`.

## Configuration

Copy `.env.example` into your hosting provider's environment-variable settings. Never commit actual tokens, API keys, Telegram login codes, 2FA passwords, or Telethon session strings to GitHub or Notion.

Notion message copying is opt-in and defaults to disabled. Enable it only after informing group members.

## Hosting constraints

A production deployment needs:
- An always-available Python runtime for normal bot polling, or a deliberately implemented webhook mode.
- Durable storage for the SQLite database and Telethon session.
- Outbound connectivity for Telegram Bot API HTTPS and Telegram MTProto connections.

Free Python hosts may sleep, erase local files, restrict outbound networking, or disallow persistent background workers. Verify these constraints before using one for the production bot. Do not treat a free preview service as reliable production hosting.

## Automatic full member sync

The Cloudflare Worker records bot-managed groups. Full participant enumeration requires the authorized Telegram user session through Telethon, so it runs separately on GitHub Actions rather than inside the Worker.

- New bot-managed groups enter the scan queue automatically when Telegram reports the bot was added.
- GitHub Actions checks the queue every 10 minutes and scans one group per run.
- Scan state is stored in the existing D1 bot_settings table; no new table is required.
- Successful scans are removed from the queue. Failed scans retry with increasing backoff.
- Required repository Actions secrets: TG_API_ID, TG_API_HASH, TG_SESSION_STRING, NOVA_SCAN_SECRET.
- Export TG_SESSION_STRING locally from the authorized Termux Telethon session. Never commit or share the session string in chat.
- The Telethon account must be a member of each group and have permission to view participants.
- Changing the Telegram bot token does not require re-authenticating the Telethon user session.
