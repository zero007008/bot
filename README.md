# Notion Telegram Group Bot

Telegram group assistant connected to the Notion API.

## Commands
- /start and /help: show commands
- /notion words: search Notion pages
- /publish Title | content: create a Notion page (admin only)
- /save: save a replied-to Telegram message in Notion; Telegram photos and image documents are uploaded as actual Notion image files (admin only)
- /broadcast message: send text to the configured group; reply to a media message with /broadcast to copy it
- /all message: mention members who have already sent a message visible to the bot (admin only)
- /status: show integration configuration
- /ask question: ask Redoom AI
- Private chat: send a message directly to talk with AI
- Group chat: mention @RedoomBot or reply to one of its messages to ask AI

## Railway variables
Set TELEGRAM_BOT_TOKEN, OPENROUTER_API_KEY, and NOTION_API_KEY. OPENROUTER_MODEL defaults to `openrouter/free`; you can override it with a model available to your OpenRouter account. AI_SYSTEM_PROMPT is optional. Set either NOTION_DATABASE_ID or NOTION_PARENT_PAGE_ID. For a database, NOTION_TITLE_PROPERTY must exactly match its title column (default: Name). Set ADMIN_IDS to comma-separated numeric Telegram user IDs. Set GROUP_CHAT_ID to restrict the bot to one group. Set SYNC_GROUP_MESSAGES=true only if the group has been informed that messages will be copied into Notion; it defaults to false.

Mount a Railway Volume at /data to preserve the member list and AI conversation context after restarts. AI conversation history is kept per chat (up to the latest 40 messages); group AI only responds when mentioned or replied to.

## Telegram setup
1. Create the bot using @BotFather and add it to your group.
2. Promote it to group admin to allow message reactions and reliable message updates.
3. If it is not an admin, disable Group Privacy in @BotFather so it can see ordinary group messages.
4. Add the Telegram numeric ID of each trusted admin to ADMIN_IDS.

## Notion setup
Create an internal integration in Notion, copy its secret into Railway Variables, then share the destination page or database with that integration. Copy the database ID into NOTION_DATABASE_ID, or use NOTION_PARENT_PAGE_ID for a parent page.

## Limitations
Telegram bots do not have a general API to enumerate every group member. /all mentions members who have sent a message visible to the bot since its member database was created. /save downloads replied-to Telegram photos and image documents, uploads their binary contents through Notion's File Upload API, and attaches them to the saved Notion page. Other attachment types are currently saved as message metadata.
