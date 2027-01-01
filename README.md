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

The Worker stores Bot API-observed group members. The Python Telethon scan is a separate capability and is not yet synchronized into the Worker D1 member table. Do not assume the Dashboard currently displays the complete Telethon scan.

## Configuration

Copy `.env.example` into your hosting provider's environment-variable settings. Never commit actual tokens, API keys, Telegram login codes, 2FA passwords, or Telethon session strings to GitHub or Notion.

Notion message copying is opt-in and defaults to disabled. Enable it only after informing group members.

## Hosting constraints

A production deployment needs:
- An always-available Python runtime for normal bot polling, or a deliberately implemented webhook mode.
- Durable storage for the SQLite database and Telethon session.
- Outbound connectivity for Telegram Bot API HTTPS and Telegram MTProto connections.

Free Python hosts may sleep, erase local files, restrict outbound networking, or disallow persistent background workers. Verify these constraints before using one for the production bot. Do not treat a free preview service as reliable production hosting.
