# Notion Telegram Group Bot

Telegram group assistant connected to the Notion API.

## Commands
- /start and /help: show commands
- /notion words: search Notion pages
- /publish Title | content: create a Notion page (admin only)
- /save: save a replied-to Telegram message or file metadata in Notion (admin only)
- /broadcast message: send text to the configured group; reply to a media message with /broadcast to copy it
- /all message: mention members who have already sent a message visible to the bot (admin only)
- /status: show integration configuration

## Railway variables
Set TELEGRAM_BOT_TOKEN and NOTION_API_KEY. Set either NOTION_DATABASE_ID or NOTION_PARENT_PAGE_ID. For a database, NOTION_TITLE_PROPERTY must exactly match its title column (default: Name). Set ADMIN_IDS to comma-separated numeric Telegram user IDs. Set GROUP_CHAT_ID to restrict the bot to one group. Set SYNC_GROUP_MESSAGES=true only if the group has been informed that messages will be copied into Notion; it defaults to false.

Mount a Railway Volume at /data to preserve the member list after restarts.

## Telegram setup
1. Create the bot using @BotFather and add it to your group.
2. Promote it to group admin to allow message reactions and reliable message updates.
3. If it is not an admin, disable Group Privacy in @BotFather so it can see ordinary group messages.
4. Add the Telegram numeric ID of each trusted admin to ADMIN_IDS.

## Notion setup
Create an internal integration in Notion, copy its secret into Railway Variables, then share the destination page or database with that integration. Copy the database ID into NOTION_DATABASE_ID, or use NOTION_PARENT_PAGE_ID for a parent page.

## Limitations
Telegram bots do not have a general API to enumerate every group member. /all mentions members who have sent a message visible to the bot since its member database was created. /save stores Telegram file metadata and file_id in Notion; it does not upload the binary file into Notion storage.


## ChatGPT HTTP bridge (prepared, opt-in)

The `chatgpt-telegram-bridge` branch adds a small HTTP endpoint that can send plain-text messages to the configured Telegram group. It is disabled unless `BRIDGE_API_KEY` is set.

Railway variables required:
- `BRIDGE_API_KEY`: a long random secret; keep it private.
- `GROUP_CHAT_ID`: the target Telegram group ID.
- Existing `TELEGRAM_BOT_TOKEN`.

Endpoint:
- `GET /health`
- `POST /v1/send-message` with JSON body `{"message":"Hello group"}` and header `Authorization: Bearer YOUR_BRIDGE_API_KEY`.

The OpenAPI schema is in `openapi.yaml`. The endpoint only sends plain text to the configured group; it does not run arbitrary bot commands, read group history, or return Telegram replies.

This branch is prepared separately and does not change the currently deployed `notion-telegram-bot` branch.
