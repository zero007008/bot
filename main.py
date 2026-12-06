import asyncio
import html
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from notion_client import Client as NotionClient
from ai_service import ask_ai, ensure_ai_tables, MODEL as AI_MODEL, API_KEY as AI_API_KEY
from bridge_api import start_bridge_server
from telegram import Update, ReactionTypeEmoji
from telegram.constants import ChatType
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(level=logging.INFO)
# Prevent HTTP client request URLs (which contain the Telegram bot token) from appearing in logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("notion-group-bot")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
NOTION_KEY = os.getenv("NOTION_API_KEY", "").strip()
DATABASE_ID = os.getenv("NOTION_DATABASE_ID", "").strip()
PARENT_PAGE_ID = os.getenv("NOTION_PARENT_PAGE_ID", "").strip()
TITLE_PROPERTY = os.getenv("NOTION_TITLE_PROPERTY", "Name").strip()
GROUP_ID = os.getenv("GROUP_CHAT_ID", "").strip()
ADMINS = {int(v) for v in os.getenv("ADMIN_IDS", "").split(",") if v.strip().lstrip("-").isdigit()}
AUTO_REACT = os.getenv("AUTO_REACT", "true").lower() == "true"
AUTO_SAVE = os.getenv("SYNC_GROUP_MESSAGES", "false").lower() == "true"
EMOJI = os.getenv("REACTION_EMOJI", "👍")
DB_FILE = os.getenv("DB_PATH", "/data/members.sqlite3")

if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS members (chat INTEGER, uid INTEGER, name TEXT, seen TEXT, PRIMARY KEY(chat,uid))")
db.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
db.commit()
ensure_ai_tables(db)
notion = NotionClient(auth=NOTION_KEY) if NOTION_KEY else None


def group_id():
    try:
        if GROUP_ID:
            return int(GROUP_ID)
        row = db.execute("SELECT value FROM bot_settings WHERE key='group_chat_id'").fetchone()
        return int(row[0]) if row else None
    except (ValueError, sqlite3.Error):
        return None


def is_group(chat):
    return bool(chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP))


def save_member(chat, user):
    if not user or user.is_bot:
        return
    name = user.full_name or user.username or str(user.id)
    db.execute("INSERT INTO members VALUES(?,?,?,?) ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name, seen=excluded.seen",
               (chat.id, user.id, name, datetime.now(timezone.utc).isoformat()))
    db.commit()


async def admin_only(update, context):
    user, chat = update.effective_user, update.effective_chat
    if not user:
        return False
    if user.id in ADMINS:
        return True
    if is_group(chat):
        try:
            member = await context.bot.get_chat_member(chat.id, user.id)
            return member.status in ("administrator", "creator")
        except Exception:
            return False
    return False


def create_notion_page(title, body):
    if not notion or not (DATABASE_ID or PARENT_PAGE_ID):
        raise RuntimeError("Configure NOTION_API_KEY and a Notion database or parent page.")
    if DATABASE_ID:
        parent = {"database_id": DATABASE_ID}
        props = {TITLE_PROPERTY: {"title": [{"text": {"content": title[:2000]}}]}}
    else:
        parent = {"page_id": PARENT_PAGE_ID}
        props = {"title": {"title": [{"text": {"content": title[:2000]}}]}}
    blocks = []
    for i in range(0, len(body), 1800):
        blocks.append({"object": "block", "type": "paragraph",
                       "paragraph": {"rich_text": [{"type": "text", "text": {"content": body[i:i+1800]}}]}})
    return notion.pages.create(parent=parent, properties=props, children=blocks[:100])


def title_of(page):
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            return "".join(x.get("plain_text", "") for x in prop.get("title", [])) or "Untitled"
    return "Untitled"


def message_text(msg):
    result = [msg.text] if msg.text else []
    if msg.caption:
        result.append(msg.caption)
    if msg.photo:
        result.append("Photo Telegram file_id: " + msg.photo[-1].file_id)
    if msg.document:
        result.append("File " + (msg.document.file_name or "document") + "; Telegram file_id: " + msg.document.file_id)
    if msg.video:
        result.append("Video Telegram file_id: " + msg.video.file_id)
    return "\n".join(result) or "Telegram attachment"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Notion Group Bot is online.\n"
        "/help - commands\n/notion <query> - search Notion\n"
        "/publish Title | content - create Notion page\n/save - save replied message to Notion\n"
        "/broadcast text - send to group (reply to media to forward it)\n"
        "/all message - mention members observed by bot\n"
        "/ask question - ask the AI\n"
        "Private chat: send any text to talk with Redoom AI. In groups, mention the bot or reply to its message.\n"
        "/status - status"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Bot: online\nNotion token: " + ("set" if notion else "missing") +
        "\nNotion destination: " + ("set" if DATABASE_ID or PARENT_PAGE_ID else "missing") +
        "\nGroup ID: " + (GROUP_ID or "auto/current group") +
        "\nAuto reaction: " + str(AUTO_REACT) + "\nAuto-save: " + str(AUTO_SAVE) +
        "\nAI: " + ("ready" if AI_API_KEY else "API key missing") + "\nAI model: " + AI_MODEL
    )


async def search_notion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = " ".join(context.args).strip()
    if not query:
        await update.effective_message.reply_text("အသုံးပြုပုံ: /notion ရှာလိုသောစာသား\nဥပမာ: /notion Bot database")
        return
    if not notion:
        await update.effective_message.reply_text(
            "NOTION_API_KEY မရရှိသေးပါ။ Railway > Redoom Bot > Variables ထဲမှာ "
            "NOTION_API_KEY ကို Notion integration secret နဲ့ ထည့်ပြီး Redeploy လုပ်ပါ။"
        )
        return
    try:
        result = await asyncio.to_thread(notion.search, query=query, page_size=6)
        pages = result.get("results", [])
        if not pages:
            await update.effective_message.reply_text("No Notion pages found.")
            return
        lines = [title_of(p) + "\n" + p.get("url", "") for p in pages]
        await update.effective_message.reply_text("\n\n".join(lines)[:4000], disable_web_page_preview=True)
    except Exception as exc:
        log.exception("Notion search error")
        await update.effective_message.reply_text("Notion error: " + str(exc)[:250])


async def publish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    raw = " ".join(context.args)
    if "|" not in raw:
        await update.effective_message.reply_text("Usage: /publish Title | page content")
        return
    title, body = [x.strip() for x in raw.split("|", 1)]
    try:
        page = await asyncio.to_thread(create_notion_page, title, body)
        await update.effective_message.reply_text("Saved to Notion: " + page.get("url", ""))
    except Exception as exc:
        log.exception("Notion page creation error")
        await update.effective_message.reply_text("Notion error: " + str(exc)[:250])


async def save_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    msg = update.effective_message.reply_to_message
    if not msg:
        await update.effective_message.reply_text("Reply to a message or file, then use /save.")
        return
    sender = msg.from_user.full_name if msg.from_user else "Unknown"
    body = "Chat: " + str(msg.chat.title or msg.chat.id) + "\nSender: " + sender + "\nDate: " + msg.date.isoformat() + "\n\n" + message_text(msg)
    try:
        page = await asyncio.to_thread(create_notion_page, "Telegram - " + sender + " - " + str(msg.message_id), body)
        await update.effective_message.reply_text("Saved: " + page.get("url", ""))
    except Exception as exc:
        await update.effective_message.reply_text("Notion error: " + str(exc)[:250])



async def setgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if not is_group(chat):
        await update.effective_message.reply_text("ဒီ command ကို target Telegram Group ထဲမှာပဲ run ပါ။")
        return
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Group Admin only.")
        return
    db.execute(
        "INSERT INTO bot_settings(key,value) VALUES('group_chat_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(chat.id),)
    )
    db.commit()
    await update.effective_message.reply_text(
        "ဒီ Group ကို Redoom Bridge ရဲ့ destination အဖြစ် သိမ်းပြီးပါပြီ။ နောက်တစ်ခါ /broadcast ကို private chat ကနေ သုံးနိုင်ပါပြီ။"
    )

async def all_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    chat = update.effective_chat
    target = group_id() or (chat.id if is_group(chat) else None)
    if not target:
        await update.effective_message.reply_text("Set GROUP_CHAT_ID or run this command in the group.")
        return
    rows = db.execute("SELECT uid,name FROM members WHERE chat=? ORDER BY seen DESC LIMIT 150", (target,)).fetchall()
    if not rows:
        await update.effective_message.reply_text("No members observed yet. Members are recorded after they send a message visible to the bot.")
        return
    text = html.escape(" ".join(context.args) or "Attention everyone!") + "\n\n"
    for uid, name in rows:
        mention = '<a href="tg://user?id=' + str(uid) + '">' + html.escape(name) + '</a> '
        if len(text) + len(mention) > 3800:
            await context.bot.send_message(target, text, parse_mode="HTML")
            text = ""
        text += mention
    if text:
        await context.bot.send_message(target, text, parse_mode="HTML")


async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    source = update.effective_message
    target = group_id() or (source.chat_id if is_group(source.chat) else None)
    if not target:
        await source.reply_text("Set GROUP_CHAT_ID or use this command in the group.")
        return
    if source.reply_to_message:
        await context.bot.copy_message(target, source.chat_id, source.reply_to_message.message_id)
        await source.reply_text("Message/media sent.")
    else:
        text = " ".join(context.args).strip()
        if not text:
            await source.reply_text("Usage: /broadcast message (or reply to a media message).")
            return
        await context.bot.send_message(target, text)
        await source.reply_text("Announcement sent.")



async def dice_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat_id = update.effective_chat.id

    if len(context.args) != 1 or not context.args[0].isdigit() or not 1 <= int(context.args[0]) <= 6:
        await msg.reply_text(
            "🎲 အသုံးပြုပုံ: /dice နံပါတ်\n"
            "ဥပမာ: /dice 4\n\n"
            "1 ကနေ 6 အထိ မင်းရွေးပေးပါ။ အဲဒီနံပါတ်ကျတဲ့သူက မေးခွန်းဖြေရမယ်။"
        )
        return

    target = int(context.args[0])
    await msg.reply_text(
        f"🎲 Dice Truth Challenge စပြီ!\n"
        f"သတ်မှတ်နံပါတ်: {target}\n"
        "မင်းနဲ့ Redoom Bot အံစာလှိမ့်နေပြီ..."
    )

    player_roll = await context.bot.send_dice(chat_id=chat_id, emoji="🎲")
    bot_roll = await context.bot.send_dice(chat_id=chat_id, emoji="🎲")
    player_value = player_roll.dice.value
    bot_value = bot_roll.dice.value

    player_lost = player_value == target
    bot_lost = bot_value == target

    if player_lost and bot_lost:
        result = (
            f"😵 နှစ်ယောက်လုံး {target} ကျသွားတယ်!\n"
            "ဒီတစ်ကြိမ်မှာ မင်းက အရင်ဖြေရမယ်။"
        )
        ask_player = True
    elif player_lost:
        result = f"💥 မင်း {target} ကျသွားလို့ ရှုံးတယ်။ မေးခွန်းဖြေရတော့မယ်!"
        ask_player = True
    elif bot_lost:
        result = f"🤖 Redoom Bot က {target} ကျသွားလို့ ရှုံးတယ်။ ဒီတစ်ကြိမ် မင်းနိုင်တယ်!"
        ask_player = False
    else:
        result = f"😎 {target} မကျဘူး။ ဒီတစ်ကြိမ် အရှုံးမရှိဘူး။ ထပ်လှိမ့်လို့ရတယ်။"
        ask_player = False

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"မင်းရလဒ်: {player_value} 🎲\n"
            f"Bot ရလဒ်: {bot_value} 🎲\n\n"
            f"{result}"
        )
    )

    if ask_player:
        try:
            question = await ask_ai(
                db, chat_id,
                "မြန်မာဘာသာဖြင့် အဖြေရခက်သော ဉာဏ်စမ်း/အတွေးအခေါ် မေးခွန်းတစ်ခုတည်း ထုတ်ပေးပါ။ "
                "အထွေထွေဗဟုသုတ၊ logic သို့မဟုတ် သင်္ချာထဲမှ တစ်ခုကို ကျပန်းရွေးပါ။ "
                "အဖြေကို မထည့်ပါနှင့်။ မေးခွန်းတိုတို၊ တိတိကျကျ ဖြစ်ပါစေ။"
            )
            question = (question or "").strip()
        except Exception:
            log.exception("Dice challenge question generation failed")
            question = ""

        if not question:
            question = (
                "မေးခွန်း: အခန်းတစ်ခန်းထဲမှာ မီးခွက် ၃ လုံးရှိပြီး အပြင်မှာ switch ၃ ခုရှိတယ်။ "
                "အခန်းထဲကို တစ်ကြိမ်သာ ဝင်ခွင့်ရှိရင် switch တစ်ခုစီက ဘယ်မီးခွက်ကို ထိန်းချုပ်သလဲ "
                "ဘယ်လိုသိနိုင်မလဲ။"
            )

        await context.bot.send_message(
            chat_id=chat_id,
            text="🧠 မင်းအတွက် ခက်ခဲတဲ့မေးခွန်းတစ်ခု!\n\n" + question[:3500] +
                 "\n\nအဖြေကို ဒီ chat ထဲမှာ ပြန်ရေးပါ။"
        )
    elif not player_lost and not bot_lost:
        await context.bot.send_message(
            chat_id=chat_id,
            text="ထပ်ကစားရန်: /dice " + str(target)
        )
    else:
        await context.bot.send_message(
            chat_id=chat_id,
            text="နံပါတ်ပြောင်းပြီး ထပ်ကစားရန် /dice 1 မှ /dice 6 အထိ သုံးပါ။"
        )


async def ask(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text("Usage: /ask your question")
        return
    try:
        await context.bot.send_chat_action(update.effective_chat.id, "typing")
        answer = await ask_ai(db, update.effective_chat.id, prompt)
        await update.effective_message.reply_text(answer[:4000])
    except Exception as exc:
        log.exception("AI request failed")
        await update.effective_message.reply_text("AI error: " + str(exc)[:300])


def parse_poll_spec(raw):
    question = ""
    options = []
    for line in raw.splitlines():
        line = line.strip()
        if line.lower().startswith(("question:", "မေးခွန်း:")):
            question = line.split(":", 1)[1].strip()
        elif line.lower().startswith(("option:", "ရွေးချယ်စရာ:")):
            value = line.split(":", 1)[1].strip().lstrip("-• ").strip()
            if value:
                options.append(value)
        elif line.startswith(("-", "•")):
            value = line.lstrip("-• ").strip()
            if value:
                options.append(value)
    return question, options


async def create_poll(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Poll ဖန်တီးခွင့်ကို Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
        return
    raw = " ".join(context.args).strip()
    parts = [part.strip() for part in raw.split("|") if part.strip()]
    if len(parts) < 3:
        await update.effective_message.reply_text(
            "အသုံးပြုပုံ:\n/poll မေးခွန်း | ရွေးချယ်စရာ ၁ | ရွေးချယ်စရာ ၂"
        )
        return
    question, options = parts[0], parts[1:]
    if len(options) > 10 or len(question) > 300 or any(len(x) > 100 for x in options):
        await update.effective_message.reply_text("မေးခွန်း 300 စာလုံးအောက်၊ ရွေးချယ်စရာ ၂ ခုမှ ၁၀ ခုအထိ (တစ်ခု 100 စာလုံးအောက်) ထည့်ပါ။")
        return
    await context.bot.send_poll(
        chat_id=update.effective_chat.id,
        question=question,
        options=options,
        is_anonymous=True,
    )


async def ai_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not msg.text or not user or user.is_bot:
        return
    if GROUP_ID and is_group(chat) and group_id() != chat.id:
        return

    prompt = msg.text.strip()
    poll_request = any(term in prompt.lower() for term in ("poll ချ", "poll လုပ်", "create poll", "make a poll", "မဲပေးခိုင်း"))
    if poll_request:
        if not await admin_only(update, context):
            await msg.reply_text("Poll ဖန်တီးခွင့်ကို Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။")
            return
        try:
            await context.bot.send_chat_action(chat.id, "typing")
            spec = await ask_ai(
                db, chat.id,
                "Create a Telegram multiple-choice poll from this request. Return ONLY this exact format, "
                "one line QUESTION: followed by the question, then 2 to 10 lines OPTION: followed by each option. "
                "Use Burmese if the request is Burmese. No markdown or explanations. Request: " + prompt
            )
            question, options = parse_poll_spec(spec)
            if not question or len(options) < 2 or len(options) > 10:
                await msg.reply_text("Poll အချက်အလက်ကို မဖန်တီးနိုင်သေးပါ။ /poll မေးခွန်း | ရွေးချယ်စရာ ၁ | ရွေးချယ်စရာ ၂ ကို သုံးပါ။")
                return
            await context.bot.send_poll(chat_id=chat.id, question=question[:300], options=[x[:100] for x in options], is_anonymous=True)
        except Exception as exc:
            log.exception("Poll creation failed")
            await msg.reply_text("Poll error: " + str(exc)[:250])
        return
    if is_group(chat):
        username = (context.bot.username or "").lower()
        mentioned = bool(username and ("@" + username) in prompt.lower())
        replied_to_bot = bool(
            msg.reply_to_message
            and msg.reply_to_message.from_user
            and msg.reply_to_message.from_user.id == context.bot.id
        )
        if not (mentioned or replied_to_bot):
            return
        if username:
            import re
            prompt = re.sub(r"@" + re.escape(username), "", prompt, flags=re.IGNORECASE).strip()
        if not prompt:
            prompt = "Please help."
    try:
        await context.bot.send_chat_action(chat.id, "typing")
        answer = await ask_ai(db, chat.id, prompt)
        await msg.reply_text(answer[:4000])
    except Exception as exc:
        log.exception("AI message failed")
        await msg.reply_text("AI error: " + str(exc)[:300])


async def group_activity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not is_group(chat) or not user or user.is_bot:
        return
    if GROUP_ID and group_id() != chat.id:
        return
    save_member(chat, user)
    if AUTO_REACT:
        try:
            await context.bot.set_message_reaction(chat.id, msg.message_id, [ReactionTypeEmoji(EMOJI)])
        except Exception as exc:
            log.debug("Reaction unavailable: %s", exc)
    if AUTO_SAVE and notion and (DATABASE_ID or PARENT_PAGE_ID) and not (msg.text or "").startswith("/"):
        body = "Group: " + str(chat.title or chat.id) + "\nSender: " + user.full_name + "\nDate: " + msg.date.isoformat() + "\n\n" + message_text(msg)
        try:
            await asyncio.to_thread(create_notion_page, "Group message - " + user.full_name + " - " + str(msg.message_id), body)
        except Exception:
            log.exception("Automatic Notion sync failed")


def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("setgroup", setgroup))
    app.add_handler(CommandHandler("dice", dice_game))
    app.add_handler(CommandHandler("roll", dice_game))
    app.add_handler(CommandHandler("ask", ask))
    app.add_handler(CommandHandler("poll", create_poll))
    app.add_handler(CommandHandler("notion", search_notion))
    app.add_handler(CommandHandler("publish", publish))
    app.add_handler(CommandHandler("save", save_reply))
    app.add_handler(CommandHandler("all", all_members))
    app.add_handler(CommandHandler("broadcast", broadcast))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message), group=-1)
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, group_activity))
    start_bridge_server()
    log.info("Notion Telegram Group Bot starting")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
