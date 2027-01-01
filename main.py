import asyncio
import html
import io
import json
import mimetypes
import logging
import os
import random
import re
import sqlite3
import httpx
import qrcode
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

from notion_client import Client as NotionClient
from ai_service import ask_ai, ensure_ai_tables, MODEL as AI_MODEL, API_KEY as AI_API_KEY
from bridge_api import start_bridge_server
from telegram import Update, ReactionTypeEmoji, InputFile, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.constants import ChatType
from telegram.ext import Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telethon import TelegramClient
from telethon.sessions import StringSession
from openpyxl import Workbook
from telethon.errors import SessionPasswordNeededError, FloodWaitError

logging.basicConfig(level=logging.INFO)
# Prevent HTTP client request URLs (which contain the Telegram bot token) from appearing in logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("notion-group-bot")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
NOTION_KEY = os.getenv("NOTION_API_KEY", "").strip()
DATABASE_ID = os.getenv("NOTION_DATABASE_ID", "").strip()
DATA_SOURCE_ID = os.getenv("NOTION_DATA_SOURCE_ID", "").strip()
PARENT_PAGE_ID = os.getenv("NOTION_PARENT_PAGE_ID", "").strip()
TITLE_PROPERTY = os.getenv("NOTION_TITLE_PROPERTY", "Name").strip()
GROUP_ID = os.getenv("GROUP_CHAT_ID", "").strip()
MEMBERS_DATA_SOURCE_ID = os.getenv("NOTION_MEMBERS_DATA_SOURCE_ID", "42f746cf-b542-817b-82ea-000b0fa54c9d").strip()
ANNE_API = os.getenv("ANNE_API", os.getenv("anne_api", "")).strip()
def music_env_list(name, fallback):
    value = os.getenv(name, "").strip()
    return [item.strip() for item in value.split(";") if item.strip()] if value else fallback


_DEFAULT_ENGLISH_SONGS = [
    "Perfect - Ed Sheeran", "Until I Found You - Stephen Sanchez",
    "Night Changes - One Direction", "A Thousand Years - Christina Perri",
    "See You Again - Wiz Khalifa ft. Charlie Puth", "Photograph - Ed Sheeran",
    "Love Story - Taylor Swift", "Someone You Loved - Lewis Capaldi",
    "Let Her Go - Passenger", "Counting Stars - OneRepublic", "Faded - Alan Walker",
    "Dandelions - Ruth B.", "Golden Hour - JVKE", "Die With A Smile - Lady Gaga Bruno Mars",
    "Shape of You - Ed Sheeran", "Memories - Maroon 5",
    "Lovely - Billie Eilish Khalid", "Attention - Charlie Puth",
    "Heat Waves - Glass Animals",
    "As It Was - Harry Styles", "Flowers - Miley Cyrus", "Anti-Hero - Taylor Swift",
    "Daylight - David Kushner", "Cruel Summer - Taylor Swift",
]
_DEFAULT_MYANMAR_SONGS = [
    "ကြယ်တွေဆီခရီး - G Fatt",
    "အစားထိုး - Bunny Phyoe",
    "Yangon To Hpa-An ဘားအံသူ - Aung Myint Myat",
    "Di Htet Po Pyi Ma Tat Naing Buu - Sai Htee Saing",
    "တရွာသားအချစ် - Hlwan Paing ft. Lil Chan",
    "We Go Apart - X-Boxin",
    "Life Of Dream - Bunny Phyoe",
    "When You Miss - Bunny Phyoe",
    "Vacation - Y Mask",
    "Pssht! - Wine Su Khine Thein",
    "More Myet Myet Ver. - Bunny Phyoe",
    "My Home - Bunny Phyoe",
    "Worlds Continue - Bunny Phyoe",
    "Good Luck - Htet Yan",
    "Kambharaasaatsaat - Bunny Phyoe",
    "Badboy - X-Boxin",
    "အဲ့ဒီ့လောက်တောင်ချစ်ရသည် - Zaw Paing & May Kha Lar",
    "တဒင်္ဂ - Bunny Phyoe",
    "The Bridegroom - Zwe Htet",
    "Lost - Htet Yan",
]
_DEFAULT_TRENDING_SONGS = [
    "Last Christmas - Wham!",
    "All I Want for Christmas Is You - Mariah Carey",
    "Rockin' Around the Christmas Tree - Brenda Lee",
    "Jingle Bell Rock - Bobby Helms",
    "Santa Tell Me - Ariana Grande",
    "Stop The Wedding! - Ashe",
    "Snowman - Sia",
    "Underneath the Tree - Kelly Clarkson",
    "BbY WOW - KAROL G ft. Judeline & rusowsky",
    "Flower In A Hurricane - Justice ft. Tame Impala, SZA & King Gizzard & The Lizard Wizard",
    "Let It Snow! Let It Snow! Let It Snow! - Dean Martin",
    "It's the Most Wonderful Time of the Year - Andy Williams",
    "Sleigh Ride - The Ronettes",
    "It's Beginning to Look a Lot Like Christmas - Michael Buble",
    "Babydoll - Jamie Miller",
    "Housewife - Tate McRae",
    "back to friends - sombr",
    "Mistletoe - Justin Bieber",
    "the cure - Olivia Rodrigo",
    "Man I Need - Olivia Dean",
    "Dai Dai - Shakira & Burna Boy",
    "VOGUE - Don Toliver ft. Tame Impala & FKA twigs",
    "Ain't In LA - ADELA",
    "Nicole Kidman - ADELA",
    "Suzuki - Fuerza Regida",
    "Earrings - Malcolm Todd",
    "End of Beginning - Djo",
    "Iris - The Goo Goo Dolls",
    "Beauty and a Beat - Justin Bieber ft. Nicki Minaj",
    "Die With A Smile - Lady Gaga & Bruno Mars",
]
# Keep the legacy MUSIC_SONGS variable working as an English-list override.
_legacy_music_songs = music_env_list("MUSIC_SONGS", [])
MUSIC_CATEGORIES = {
    "မြန်မာ": music_env_list("MUSIC_MYANMAR_SONGS", _DEFAULT_MYANMAR_SONGS),
    "English": music_env_list("MUSIC_ENGLISH_SONGS", _legacy_music_songs or _DEFAULT_ENGLISH_SONGS),
    "Trending": music_env_list("MUSIC_TRENDING_SONGS", _DEFAULT_TRENDING_SONGS),
}


def normalize_music_song(song):
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", str(song), flags=re.UNICODE)).strip().casefold()


def choose_unsent_music():
    sent_songs = {
        normalize_music_song(row[0])
        for row in db.execute("SELECT DISTINCT song FROM music_sent").fetchall()
    }
    category_counts = {
        category: sum(1 for song in songs if normalize_music_song(song) in sent_songs)
        for category, songs in MUSIC_CATEGORIES.items()
    }
    # Keep the three categories balanced, then choose randomly within the next available one.
    for category in sorted(MUSIC_CATEGORIES, key=lambda name: category_counts[name]):
        available = [
            song for song in MUSIC_CATEGORIES[category]
            if normalize_music_song(song) not in sent_songs
        ]
        if available:
            return category, random.choice(available)
    return None, None
MUSIC_TIMEZONE = ZoneInfo("Asia/Yangon")
MUSIC_HOURS = (8, 13, 19)
ADMINS = {int(v) for v in os.getenv("ADMIN_IDS", "").split(",") if v.strip().lstrip("-").isdigit()}
AUTO_REACT = os.getenv("AUTO_REACT", "true").lower() == "true"
AUTO_SAVE = os.getenv("SYNC_GROUP_MESSAGES", "false").lower() == "true"
# Limit Notion writes: refresh group percentages at most once per minute while messages arrive.
last_activity_refresh = {}
EMOJI = os.getenv("REACTION_EMOJI", "👍")
DB_FILE = os.getenv("DB_PATH", "/persistent/members.sqlite3")
TG_API_ID = int(os.getenv("TG_API_ID", "0") or 0)
TG_API_HASH = os.getenv("TG_API_HASH", "").strip()
TG_SESSION_PATH = os.getenv("TG_SESSION_PATH", "/persistent/telegram_user")

if not TOKEN:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS members (chat INTEGER, uid INTEGER, name TEXT, seen TEXT, PRIMARY KEY(chat,uid))")
db.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
db.execute("CREATE TABLE IF NOT EXISTS dice_games (chat_id INTEGER PRIMARY KEY, target INTEGER NOT NULL, player1_id INTEGER NOT NULL, player1_name TEXT NOT NULL, player2_id INTEGER, player2_name TEXT, turn_id INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1)")
db.execute("CREATE TABLE IF NOT EXISTS dice_players (chat_id INTEGER NOT NULL, uid INTEGER NOT NULL, name TEXT NOT NULL, joined_order INTEGER NOT NULL, round_rolled INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id,uid))")
dice_columns = {row[1] for row in db.execute("PRAGMA table_info(dice_games)").fetchall()}
if "is_closed" not in dice_columns:
    db.execute("ALTER TABLE dice_games ADD COLUMN is_closed INTEGER NOT NULL DEFAULT 0")
if "round_no" not in dice_columns:
    db.execute("ALTER TABLE dice_games ADD COLUMN round_no INTEGER NOT NULL DEFAULT 1")
db.execute("CREATE TABLE IF NOT EXISTS music_sent (run_date TEXT NOT NULL, slot TEXT NOT NULL, song TEXT NOT NULL, PRIMARY KEY(run_date,slot))")
db.execute("CREATE TABLE IF NOT EXISTS activity_counts (chat INTEGER NOT NULL, uid INTEGER NOT NULL, day TEXT NOT NULL, name TEXT NOT NULL, message_count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat,uid,day))")
db.execute("""CREATE TABLE IF NOT EXISTS group_mention_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    sender_uid INTEGER NOT NULL,
    sender_name TEXT NOT NULL DEFAULT '',
    target_uid INTEGER,
    target_name TEXT NOT NULL DEFAULT '',
    target_username TEXT NOT NULL DEFAULT '',
    mention_type TEXT NOT NULL DEFAULT 'mention',
    created_at TEXT NOT NULL
)""")
db.execute("CREATE INDEX IF NOT EXISTS idx_group_mentions_chat_day ON group_mention_activity(chat_id,day)")
db.commit()

# Track every Telegram group where the bot is present. This is additive and
# migrates known groups from the existing member cache without deleting data.
db.execute("""CREATE TABLE IF NOT EXISTS bot_groups (
    chat_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT 'supergroup',
    username TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    added_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
)""")
_stamp = datetime.now(timezone.utc).isoformat()
db.execute("""INSERT OR IGNORE INTO bot_groups(chat_id,title,type,status,added_at,last_seen)
    SELECT chat, '', 'supergroup', 'active', COALESCE(MIN(seen), ?), COALESCE(MAX(seen), ?)
    FROM members GROUP BY chat""", (_stamp, _stamp))
if GROUP_ID.lstrip("-").isdigit():
    db.execute("""INSERT OR IGNORE INTO bot_groups(chat_id,title,type,status,added_at,last_seen)
        VALUES(?, '', 'supergroup', 'active', ?, ?)""", (int(GROUP_ID), _stamp, _stamp))
# Preserve the legacy /setgroup destination as a discovered group during migration.
_legacy_group = db.execute("SELECT value FROM bot_settings WHERE key='group_chat_id'").fetchone()
if _legacy_group and str(_legacy_group[0]).lstrip("-").isdigit():
    db.execute("""INSERT OR IGNORE INTO bot_groups(chat_id,title,type,status,added_at,last_seen)
        VALUES(?, '', 'supergroup', 'active', ?, ?)""", (int(_legacy_group[0]), _stamp, _stamp))
# Recover groups with historical activity even if their member cache is empty.
db.execute("""INSERT OR IGNORE INTO bot_groups(chat_id,title,type,status,added_at,last_seen)
    SELECT DISTINCT chat, '', 'supergroup', 'active', ?, ? FROM activity_counts""", (_stamp, _stamp))
db.commit()
ensure_ai_tables(db)
notion = NotionClient(auth=NOTION_KEY, notion_version="2025-09-03") if NOTION_KEY else None


def group_id():
    try:
        if GROUP_ID:
            return int(GROUP_ID)
        row = db.execute("SELECT value FROM bot_settings WHERE key='group_chat_id'").fetchone()
        return int(row[0]) if row else None
    except (ValueError, sqlite3.Error):
        return None


def auto_save_enabled():
    row = db.execute("SELECT value FROM bot_settings WHERE key='auto_save_enabled'").fetchone()
    return (row[0].lower() == "true") if row else AUTO_SAVE


def set_auto_save_enabled(enabled):
    db.execute(
        "INSERT INTO bot_settings(key,value) VALUES('auto_save_enabled',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ("true" if enabled else "false",),
    )
    db.commit()


def is_group(chat):
    return bool(chat and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP))


def register_group(chat, status="active"):
    """Upsert a group observed by the bot; never rely on a single GROUP_CHAT_ID."""
    if not is_group(chat):
        return
    stamp = datetime.now(timezone.utc).isoformat()
    db.execute("""INSERT INTO bot_groups(chat_id,title,type,username,status,added_at,last_seen)
        VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(chat_id) DO UPDATE SET
          title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE bot_groups.title END,
          type=excluded.type,
          username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE bot_groups.username END,
          status=excluded.status,
          last_seen=excluded.last_seen""",
        (chat.id, chat.title or "", str(chat.type), getattr(chat, "username", "") or "",
         status, stamp, stamp))
    db.commit()


def save_member(chat, user):
    if not user or user.is_bot:
        return
    register_group(chat)
    name = user.full_name or user.username or str(user.id)
    db.execute("INSERT INTO members VALUES(?,?,?,?) ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name, seen=excluded.seen",
               (chat.id, user.id, name, datetime.now(timezone.utc).isoformat()))
    db.commit()


async def admin_only(update, context):
    user, chat = update.effective_user, update.effective_chat
    if not user:
        return False
    if user.id in ADMINS or user.id == int(os.getenv("NOVA_OWNER_ID", "0") or 0):
        return True
    try:
        role_row = db.execute("SELECT role FROM team_roles WHERE user_id=?", (user.id,)).fetchone()
        if role_row and role_row[0] == "Admin":
            return True
    except sqlite3.Error:
        pass
    target = chat.id if is_group(chat) else group_id()
    if target:
        try:
            member = await context.bot.get_chat_member(target, user.id)
            return member.status in ("administrator", "creator")
        except Exception:
            return False
    return False


def resolve_notion_data_source_id():
    if DATA_SOURCE_ID:
        return DATA_SOURCE_ID
    if not DATABASE_ID:
        raise RuntimeError("Set NOTION_DATABASE_ID or NOTION_DATA_SOURCE_ID in Railway Variables.")

    database = notion.databases.retrieve(database_id=DATABASE_ID)
    sources = database.get("data_sources", [])
    if not sources:
        raise RuntimeError("The configured Notion database has no data sources.")

    if len(sources) == 1:
        return sources[0]["id"]

    # The Documents source is the intended destination in this workspace.
    matches = [
        source for source in sources
        if (source.get("name") or "").strip().casefold() == "documents"
    ]
    if len(matches) == 1:
        return matches[0]["id"]

    raise RuntimeError(
        "This Notion database has multiple data sources. "
        "Set NOTION_DATA_SOURCE_ID to the intended collection ID in Railway Variables."
    )


def create_notion_page(title, body, image_upload_id=None):
    if not notion or not (DATABASE_ID or DATA_SOURCE_ID or PARENT_PAGE_ID):
        raise RuntimeError("Configure NOTION_API_KEY and a Notion data source or parent page.")

    if DATABASE_ID or DATA_SOURCE_ID:
        data_source_id = resolve_notion_data_source_id()
        parent = {"type": "data_source_id", "data_source_id": data_source_id}
        props = {TITLE_PROPERTY: {"title": [{"text": {"content": title[:2000]}}]}}
    else:
        parent = {"type": "page_id", "page_id": PARENT_PAGE_ID}
        props = {"title": {"title": [{"text": {"content": title[:2000]}}]}}

    blocks = []
    for i in range(0, len(body), 1800):
        blocks.append({"object": "block", "type": "paragraph",
                       "paragraph": {"rich_text": [{"type": "text", "text": {"content": body[i:i+1800]}}]}})
    if image_upload_id:
        blocks.append({
            "object": "block",
            "type": "image",
            "image": {
                "type": "file_upload",
                "file_upload": {"id": image_upload_id},
            },
        })
    return notion.pages.create(parent=parent, properties=props, children=blocks[:100])



def sync_member_records_to_notion(group, records):
    """Upsert the current Telegram group directory into the dedicated Notion data source."""
    if not notion:
        raise RuntimeError("NOTION_API_KEY is not configured.")
    data_source_id = MEMBERS_DATA_SOURCE_ID
    existing = {}
    cursor = None
    while True:
        args = {"data_source_id": data_source_id, "page_size": 100,
                "filter": {"property": "Group ID", "number": {"equals": int(group)}}}
        if cursor:
            args["start_cursor"] = cursor
        result = notion.data_sources.query(**args)
        for page in result.get("results", []):
            props = page.get("properties", {})
            uid_prop = props.get("Telegram User ID", {})
            uid = uid_prop.get("number")
            if uid is not None:
                existing[int(uid)] = page["id"]
        if not result.get("has_more"):
            break
        cursor = result.get("next_cursor")

    synced_at = datetime.now(timezone.utc).isoformat()
    for record in records:
        uid = int(record["id"])
        first = record.get("first_name") or ""
        last = record.get("last_name") or ""
        username = record.get("username") or ""
        display_name = " ".join(x for x in (first, last) if x).strip() or username or "အမည်မသိ Member"
        last_seen = record.get("seen") or synced_at
        properties = {
            "Name": {"title": [{"text": {"content": display_name[:2000]}}]},
            "Telegram User ID": {"number": uid},
            "Username": {"rich_text": [{"text": {"content": username[:2000]}}] if username else []},
            "First Name": {"rich_text": [{"text": {"content": first[:2000]}}] if first else []},
            "Last Name": {"rich_text": [{"text": {"content": last[:2000]}}] if last else []},
            "Group ID": {"number": int(group)},
            "Status": {"select": {"name": "Active"}},
            "Last Seen": {"date": {"start": last_seen}},
            "Synced At": {"date": {"start": synced_at}},
        }
        page_id = existing.get(uid)
        if page_id:
            # Deliberately do not include "NUCS -ID" in sync properties: this is a manually maintained field.
            # Notion partial property updates leave omitted fields unchanged.
            notion.pages.update(page_id=page_id, properties=properties)
        else:
            page = notion.pages.create(
                parent={"type": "data_source_id", "data_source_id": data_source_id},
                properties=properties,
            )
            existing[uid] = page["id"]
    return len(records)

def upload_notion_file(filename, content_type, file_bytes):
    if not notion:
        raise RuntimeError("NOTION_API_KEY is not configured.")

    upload = notion.file_uploads.create(
        mode="single_part",
        filename=filename,
        content_type=content_type,
    )
    upload_id = upload["id"]
    result = notion.file_uploads.send(
        upload_id,
        file=(filename, io.BytesIO(file_bytes), content_type),
    )
    if result.get("status") != "uploaded":
        raise RuntimeError("Notion file upload did not finish: " + str(result.get("status")))
    return upload_id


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
        result.append("Photo attachment")
    if msg.document:
        result.append("File " + (msg.document.file_name or "document") + "; Telegram file_id: " + msg.document.file_id)
    if msg.video:
        result.append("Video Telegram file_id: " + msg.video.file_id)
    return "\n".join(result) or "Telegram attachment"


async def send_music_track(bot, target, song, slot_label):
    if not ANNE_API:
        raise RuntimeError("ANNE_API is missing in Railway Variables.")

    url = "https://api.alonexraj.shop/download"
    params = {"url": song, "type": "audio", "api_key": ANNE_API}
    retryable_statuses = {429, 500, 502, 503, 504}
    audio_bytes = None
    content_type = ""

    # The provider intermittently returns 500/503. Retry transient failures,
    # but never log the request URL because it contains the API key.
    async with httpx.AsyncClient(timeout=httpx.Timeout(150.0), follow_redirects=True) as client:
        for attempt in range(1, 4):
            try:
                response = await client.get(url, params=params)
                if response.status_code in retryable_statuses:
                    if attempt == 3:
                        raise RuntimeError(
                            f"Music provider remained unavailable (HTTP {response.status_code}) after 3 attempts."
                        )
                    retry_after = response.headers.get("Retry-After", "")
                    try:
                        delay = min(30.0, max(1.0, float(retry_after))) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    log.warning(
                        "Music provider temporary HTTP %s for '%s' (attempt %s/3); retrying in %.1fs.",
                        response.status_code, song, attempt, delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                response.raise_for_status()
                content_type = (response.headers.get("content-type") or "").lower()
                audio_bytes = response.content
                break
            except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
                if attempt == 3:
                    raise RuntimeError(
                        f"Music provider connection failed after 3 attempts ({type(exc).__name__})."
                    ) from None
                delay = 2 ** attempt
                log.warning(
                    "Music provider connection issue for '%s' (attempt %s/3); retrying in %.1fs.",
                    song, attempt, delay,
                )
                await asyncio.sleep(delay)

    if audio_bytes is None:
        raise RuntimeError("Music provider did not return an audio file after retries.")
    if not audio_bytes or "json" in content_type or content_type.startswith("text/"):
        raise RuntimeError("AnnieMusic did not return an audio file.")
    # Telegram Bot API cloud uploads are limited to 50 MB.
    if len(audio_bytes) > 50 * 1024 * 1024:
        raise RuntimeError("The audio file is larger than Telegram's 50 MB upload limit.")

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", song).strip("._")[:70] or "daily-song"
    audio_file = InputFile(io.BytesIO(audio_bytes), filename=safe_name + ".m4a")
    await bot.send_audio(
        chat_id=target,
        audio=audio_file,
        title=song[:64],
        caption="🎵 Redoom Music · " + slot_label,
    )


async def send_scheduled_song(app, run_at):
    target = group_id()
    if not target:
        log.warning("Daily music skipped: GROUP_CHAT_ID is not set. Run /setgroup in the target group.")
        return

    run_date = run_at.date().isoformat()
    slot = run_at.strftime("%H:%M")
    if db.execute("SELECT 1 FROM music_sent WHERE run_date=? AND slot=?", (run_date, slot)).fetchone():
        return

    category, song = choose_unsent_music()
    if not song:
        log.warning("Daily music stopped: every configured Myanmar, English and Trending track has already been sent. Add fresh tracks with MUSIC_MYANMAR_SONGS, MUSIC_ENGLISH_SONGS or MUSIC_TRENDING_SONGS.")
        return

    try:
        await send_music_track(app.bot, target, song, category + " · " + slot)
        db.execute(
            "INSERT OR IGNORE INTO music_sent(run_date,slot,song) VALUES(?,?,?)",
            (run_date, slot, song),
        )
        db.commit()
        log.info("Daily music sent: [%s] %s (%s %s)", category, song, run_date, slot)
    except Exception:
        log.exception("Daily music delivery failed for slot %s", slot)


async def music_scheduler(app):
    if not ANNE_API:
        log.warning("Daily music scheduler disabled: set ANNE_API in Railway Variables.")
        return

    while True:
        now = datetime.now(MUSIC_TIMEZONE)
        candidates = [
            now.replace(hour=hour, minute=0, second=0, microsecond=0)
            for hour in MUSIC_HOURS
        ]
        next_run = next((item for item in candidates if item > now), None)
        if next_run is None:
            tomorrow = now.date().fromordinal(now.date().toordinal() + 1)
            next_run = now.replace(
                year=tomorrow.year, month=tomorrow.month, day=tomorrow.day,
                hour=MUSIC_HOURS[0], minute=0, second=0, microsecond=0,
            )
        await asyncio.sleep(max(1, (next_run - datetime.now(MUSIC_TIMEZONE)).total_seconds()))
        await send_scheduled_song(app, next_run)


async def discover_bot_groups(app):
    """Discover existing groups through the authorized MTProto account and verify Nova's membership."""
    client = app.bot_data.get("mtproto_client")
    if not client or not await client.is_user_authorized():
        return 0
    discovered = checked = 0
    try:
        async for dialog in client.iter_dialogs(limit=500):
            if not getattr(dialog, "is_group", False):
                continue
            checked += 1
            try:
                chat = await app.bot.get_chat(dialog.id)
                membership = await app.bot.get_chat_member(chat.id, app.bot.id)
                if membership.status in ("member", "administrator", "creator"):
                    register_group(chat, "active")
                    discovered += 1
            except Exception as exc:
                log.debug("Skipping dialog %s during bot-group discovery: %s", dialog.id, type(exc).__name__)
    except Exception:
        log.exception("Existing Telegram group discovery failed")
    log.info("Group discovery finished: %s active bot groups found among %s dialogs.", discovered, checked)
    return discovered


async def post_init(app):
    app.bot_data["music_scheduler_task"] = asyncio.create_task(music_scheduler(app))
    if TG_API_ID and TG_API_HASH:
        imported_session_path = Path(TG_SESSION_PATH + ".sessionstring")
        if imported_session_path.exists():
            session_value = imported_session_path.read_text(encoding="utf-8").strip()
            client = TelegramClient(StringSession(session_value), TG_API_ID, TG_API_HASH)
            log.info("Loading imported MTProto StringSession from persistent storage.")
        else:
            client = TelegramClient(TG_SESSION_PATH, TG_API_ID, TG_API_HASH)
        await client.connect()
        app.bot_data["mtproto_client"] = client
        authorized = await client.is_user_authorized()
        log.info("MTProto client connected; authorized=%s", authorized)
        if authorized:
            await discover_bot_groups(app)
    else:
        log.warning("MTProto login disabled: set TG_API_ID and TG_API_HASH in Railway Variables.")


async def post_shutdown(app):
    mt_client = app.bot_data.get("mtproto_client")
    if mt_client:
        await mt_client.disconnect()
    task = app.bot_data.get("music_scheduler_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user:
        await update.effective_message.reply_text(f"Your Telegram ID: {update.effective_user.id}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "Notion Group Bot is online.\n"
        "/help - commands\n/notion <query> - search Notion\n"
        "/publish Title | content - create Notion page\n/save - save replied message to Notion\n"
        "/broadcast text - send to group (reply to media to forward it)\n"
        "/members - export Notion member database as Excel\n"
        "/syncmembers - refresh members across all connected groups\n"
        "/all message - mention all group members\n"
        "/mtlogin +phone - connect Telegram account in private chat\n"
        "/mtstatus - check Telegram account connection\n"
        "/ask question - ask the AI\n"
        "Private chat: send any text to talk with Redoom AI. In groups, mention the bot or reply to its message.\n"
        "/autosave on|off - silent auto-save\n"
        "/activity - private activity report for admins\n"
        "/status - status"
    )
    reply_markup = None
    if update.effective_chat and update.effective_chat.type == ChatType.PRIVATE:
        mini_app_url = os.getenv("TEAM_MINI_APP_URL", "").strip()
        if not mini_app_url:
            railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
            if railway_domain:
                mini_app_url = railway_domain if railway_domain.startswith("http") else "https://" + railway_domain
                mini_app_url = mini_app_url.rstrip("/") + "/team"
        if mini_app_url.startswith("https://"):
            reply_markup = InlineKeyboardMarkup([[
                InlineKeyboardButton("📊 Open Team Dashboard", web_app=WebAppInfo(url=mini_app_url))
            ]])
    await update.effective_message.reply_text(text, reply_markup=reply_markup)

def extract_song_request(text):
    cleaned = text.strip()
    # Accept both "Anne" (the user's shorthand) and "AnnieMusic".
    cleaned = re.sub(r"(?i)annie\s*music|annie|anne|အန်နီ", " ", cleaned)
    cleaned = re.sub(r"သီချင်း|သချင်း|သီခ်င္း|တစ်ပုဒ်လောက်|တစ်ပုဒ်|တပုဒ်လောက်|တပုဒ်|လောက်|ကနေ|ပေးပါ|ပို့ပေးပါ|ဖွင့်ပေးပါ|လိုချင်တယ်|လိုချင်လို့|တောင်းချင်တယ်|ပို့|ပေး|လေး|တစ်ပုဒ်လောက်|တစ်ပုဒ်", " ", cleaned)
    cleaned = re.sub(r"[,။!?၊:：]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
    return cleaned


async def requested_song(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    song = " ".join(context.args).strip()
    if not song:
        await msg.reply_text("ဘယ်သီချင်းနာမည်ကို Annie ကနေ ပို့ပေးရမလဲ? သီချင်းနာမည် ဒါမှမဟုတ် YouTube link ပို့ပေးပါ။")
        return
    try:
        await context.bot.send_chat_action(update.effective_chat.id, "upload_audio")
        await send_music_track(context.bot, update.effective_chat.id, song, "တောင်းဆိုမှု")
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code == 403:
            message = "Annie API Key မှားနေတယ်။ Railway Variables ထဲက ANNE_API ကို စစ်ပေးပါ။"
        elif code == 429:
            message = "Annie API ရဲ့ request limit ပြည့်နေတယ်။ နောက်မှ ထပ်စမ်းပါ။"
        else:
            message = f"Annie API က error ပြန်ပေးတယ် ({code})။ နောက်တစ်ခါ ထပ်စမ်းပါ။"
        await msg.reply_text(message)
        log.warning("On-demand AnnieMusic request failed with HTTP %s", code)
    except Exception:
        log.exception("On-demand AnnieMusic request failed")
        await msg.reply_text("သီချင်းကို အခုမရယူနိုင်သေးဘူး။ သီချင်းနာမည် ဒါမှမဟုတ် link ကို ပြန်စမ်းပေးပါ။")


def activity_snapshot(chat_id, day):
    return db.execute(
        "SELECT uid,name,message_count FROM activity_counts WHERE chat=? AND day=? ORDER BY message_count DESC",
        (chat_id, day),
    ).fetchall()


def update_notion_activity(chat_id, rows):
    if not notion:
        raise RuntimeError("NOTION_API_KEY is not configured.")
    counts = {int(uid): int(count) for uid, _name, count in rows}
    total_messages = sum(counts.values())

    # Count all human members in the shared Notion directory (all groups).
    all_member_ids = set()
    all_cursor = None
    while True:
        all_args = {"data_source_id": MEMBERS_DATA_SOURCE_ID, "page_size": 100}
        if all_cursor:
            all_args["start_cursor"] = all_cursor
        all_result = notion.data_sources.query(**all_args)
        for page in all_result.get("results", []):
            props = page.get("properties", {})
            status_name = (props.get("Status", {}).get("select") or {}).get("name", "Active")
            if status_name in ("Bot", "Deleted"):
                continue
            uid_value = (props.get("Telegram User ID") or {}).get("number")
            if uid_value is not None:
                all_member_ids.add(int(uid_value))
        if not all_result.get("has_more"):
            break
        all_cursor = all_result.get("next_cursor")

    # Update Activity % only for members of the current group.
    cursor = None
    group_members = active_members = updated = 0
    while True:
        args = {
            "data_source_id": MEMBERS_DATA_SOURCE_ID,
            "page_size": 100,
            "filter": {"property": "Group ID", "number": {"equals": int(chat_id)}},
        }
        if cursor:
            args["start_cursor"] = cursor
        result = notion.data_sources.query(**args)
        for page in result.get("results", []):
            props = page.get("properties", {})
            status_name = (props.get("Status", {}).get("select") or {}).get("name", "Active")
            if status_name in ("Bot", "Deleted"):
                continue
            uid_value = (props.get("Telegram User ID") or {}).get("number")
            if uid_value is None:
                continue
            uid = int(uid_value)
            group_members += 1
            member_messages = counts.get(uid, 0)
            if member_messages:
                active_members += 1
            share = round(member_messages * 100 / total_messages, 2) if total_messages else 0.0
            notion.pages.update(page_id=page["id"], properties={"Activity %": {"number": share}})
            updated += 1
        if not result.get("has_more"):
            break
        cursor = result.get("next_cursor")

    return {
        "total_members": len(all_member_ids),
        "group_members": group_members,
        "active_members": active_members,
        "active_rate": round(active_members * 100 / group_members, 2) if group_members else 0.0,
        "total_messages": total_messages,
        "updated": updated,
    }

async def send_activity_report(update, context, day):
    chat = update.effective_chat
    target = group_id() or (chat.id if is_group(chat) else None)
    if not target:
        if not is_group(chat):
            await update.effective_message.reply_text("Target Group မသတ်မှတ်ရသေးပါ။ Group ထဲမှာ /setgroup အရင်လုပ်ပါ။")
        return
    rows = await asyncio.to_thread(activity_snapshot, target, day)
    stats, error = None, None
    try:
        stats = await asyncio.to_thread(update_notion_activity, target, rows)
    except Exception as exc:
        log.exception("Notion activity percentage update failed")
        error = type(exc).__name__
    total_messages = sum(int(row[2]) for row in rows)
    active_senders = sum(1 for row in rows if int(row[2]) > 0)
    top = [f"{i}. {name[:45]} — {count} ({count * 100 / total_messages:.2f}%)"
           for i, (_uid, name, count) in enumerate(rows[:10], 1)] if total_messages else ["ဒီနေ့ message မရှိသေးပါ။"]
    if stats:
        report = (f"📊 Group Activity · {day}\nMembers: {stats['total_members']} (Notion DB total)\n"
                  f"Active members: {stats['active_members']}\n"
                  f"Active member rate: {stats['active_rate']:.2f}% ({stats['active_members']}/{stats['group_members']} current group)\n"
                  f"Messages: {stats['total_messages']}\n"
                  f"Notion Activity % updated: {stats['updated']}\n\n" + "\n".join(top))
    else:
        report = (f"📊 Group Activity · {day}\nActive senders: {active_senders}\n"
                  f"Messages: {total_messages}\nNotion update failed: {error}\n\n" + "\n".join(top))
    admin_ids = set(ADMINS)
    try:
        admin_ids.update(x.user.id for x in await context.bot.get_chat_administrators(target))
    except Exception:
        log.exception("Could not read group admins")
    if update.effective_user and await admin_only(update, context):
        admin_ids.add(update.effective_user.id)
    sent = 0
    for admin_id in admin_ids:
        try:
            await context.bot.send_message(chat_id=admin_id, text=report[:4000])
            sent += 1
        except Exception as exc:
            log.info("Private activity report skipped (%s)", type(exc).__name__)
    if not is_group(chat):
        await update.effective_message.reply_text(
            f"Activity report ကို Admin {sent} ယောက်ဆီ Private ပို့ပြီးပါပြီ။" if sent
            else "Admin များ Bot ကို /start လုပ်ထားမှ Private report ရောက်ပါမယ်။"
        )


async def auto_save_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        if not is_group(update.effective_chat):
            await update.effective_message.reply_text("အသုံးပြုပုံ: /autosave on သို့မဟုတ် /autosave off")
        return
    enabled = context.args[0].lower() == "on"
    if enabled and (not notion or not MEMBERS_DATA_SOURCE_ID):
        if not is_group(update.effective_chat):
            await update.effective_message.reply_text("Notion API သို့မဟုတ် Members Data Source မချိတ်ထားပါ။")
        return
    set_auto_save_enabled(enabled)
    message = ("Auto-save ဖွင့်ပြီးပါပြီ။ Message များကို Notion သိမ်းပြီး Activity % တွက်ပါမယ်။"
               if enabled else "Auto-save ပိတ်ပြီးပါပြီ။")
    if is_group(update.effective_chat):
        try:
            await context.bot.send_message(chat_id=update.effective_user.id, text=message)
        except Exception:
            log.info("Private auto-save confirmation unavailable; group stays silent.")
        return
    await update.effective_message.reply_text(message)


async def activity_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        return
    await send_activity_report(update, context, datetime.now(MUSIC_TIMEZONE).date().isoformat())


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "Bot: online\nNotion token: " + ("set" if notion else "missing") +
        "\nNotion destination: " + ("set" if DATABASE_ID or DATA_SOURCE_ID or PARENT_PAGE_ID else "missing") +
        "\nGroup ID: " + (GROUP_ID or "auto/current group") +
        "\nAuto reaction: " + str(AUTO_REACT) + "\nAuto-save: " + str(auto_save_enabled()) +
        "\nAI: " + ("ready" if AI_API_KEY else "API key missing") + "\nAI model: " + AI_MODEL +
        "\nDaily music: " + ("enabled" if ANNE_API else "ANNE_API missing") +
        "\nMusic schedule: 08:00, 13:00, 19:00 (Asia/Yangon)"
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
        result = await asyncio.to_thread(
            notion.search, query=query, page_size=6,
            filter={"property": "object", "value": "page"}
        )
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
        image_upload_id = None
        if msg.photo:
            telegram_file = await context.bot.get_file(msg.photo[-1].file_id)
            file_bytes = bytes(await telegram_file.download_as_bytearray())
            filename = f"telegram-{msg.chat.id}-{msg.message_id}.jpg"
            image_upload_id = await asyncio.to_thread(
                upload_notion_file, filename, "image/jpeg", file_bytes
            )
        elif msg.document and (msg.document.mime_type or "").lower().startswith("image/"):
            telegram_file = await context.bot.get_file(msg.document.file_id)
            file_bytes = bytes(await telegram_file.download_as_bytearray())
            filename = msg.document.file_name or f"telegram-{msg.chat.id}-{msg.message_id}"
            content_type = msg.document.mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
            image_upload_id = await asyncio.to_thread(
                upload_notion_file, filename, content_type, file_bytes
            )

        page = await asyncio.to_thread(
            create_notion_page,
            "Telegram - " + sender + " - " + str(msg.message_id),
            body,
            image_upload_id,
        )
        await update.effective_message.reply_text("Saved: " + page.get("url", ""))
    except Exception as exc:
        log.exception("Notion save error")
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

async def _finish_mtproto_qr(context, chat_id, photo_message, qr_login):
    """Wait for the owner's QR confirmation and handle Telegram 2FA if required."""
    try:
        await qr_login.wait(timeout=90)
        caption = "Telegram account ချိတ်ဆက်ပြီးပါပြီ။ ✅ /mtstatus နဲ့ စစ်ပါ။"
    except SessionPasswordNeededError:
        context.application.bot_data["mtproto_2fa_pending"] = True
        caption = (
            "QR ကို အတည်ပြုပြီးပါပြီ။ Telegram မှာ Two-Step Verification ဖွင့်ထားလို့ "
            "နောက်ဆုံးအဆင့်ကျန်နေပါတယ်။\n"
            "ကိုယ့် Bot Private Chat မှာ /mt2fa သင့်စကားဝှက် လို့ပို့ပါ။ "
            "ပို့တဲ့ Message ကို Bot က ချက်ချင်းဖျက်ပါမယ်။"
        )
    except asyncio.TimeoutError:
        caption = "QR သက်တမ်းကုန်သွားပါပြီ။ ပြန်စရန် /mtlogin ကို ပို့ပါ။"
    except Exception as exc:
        log.warning("MTProto QR login failed: %s: %s", type(exc).__name__, str(exc)[:180])
        caption = "QR Login မအောင်မြင်ပါ။ /mtlogin နဲ့ QR အသစ်ပြန်ယူပါ။"
    finally:
        if context.application.bot_data.get("mtproto_qr_login") is qr_login:
            context.application.bot_data.pop("mtproto_qr_login", None)
            context.application.bot_data.pop("mtproto_qr_task", None)

    try:
        await context.bot.edit_message_caption(
            chat_id=chat_id,
            message_id=photo_message.message_id,
            caption=caption,
        )
    except Exception:
        await context.bot.send_message(chat_id=chat_id, text=caption)


async def mtproto_login(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat = update.effective_message, update.effective_chat
    if not chat or chat.type != ChatType.PRIVATE:
        await msg.reply_text("လုံခြုံရေးအတွက် ဒီ command ကို Bot private chat မှာပဲ သုံးပါ။")
        return
    if not await admin_only(update, context):
        await msg.reply_text("Group Admin သာ login လုပ်နိုင်ပါတယ်။")
        return

    client = context.application.bot_data.get("mtproto_client")
    if not client:
        await msg.reply_text("Railway Variables ထဲမှာ TG_API_ID နဲ့ TG_API_HASH လိုအပ်ပါတယ်။")
        return
    if await client.is_user_authorized():
        await msg.reply_text("Telegram account ချိတ်ဆက်ပြီးသားပါ။ /mtstatus နဲ့ စစ်နိုင်ပါတယ်။")
        return

    phone = " ".join(context.args).strip()
    if not phone:
        active_task = context.application.bot_data.get("mtproto_qr_task")
        if active_task and not active_task.done():
            await msg.reply_text("QR Login လုပ်နေဆဲပါ။ ပို့ထားတဲ့ QR ကို Telegram > Settings > Devices > Link Desktop Device ကနေ Scan လုပ်ပါ။")
            return
        try:
            qr_login = await client.qr_login()
            qr_image = qrcode.make(qr_login.url)
            image_buffer = io.BytesIO()
            qr_image.save(image_buffer, format="PNG")
            image_buffer.seek(0)
            photo_message = await msg.reply_photo(
                photo=InputFile(image_buffer, filename="telegram-login-qr.png"),
                caption=(
                    "🔐 Telegram QR Login\n\n"
                    "Telegram → Settings → Devices → Link Desktop Device မှာ Scan လုပ်ပြီး Confirm လုပ်ပါ။\n"
                    "QR ကို တခြားသူနဲ့ မမျှဝေပါနဲ့။ သက်တမ်း 90 စက္ကန့်။"
                ),
            )
            context.application.bot_data["mtproto_qr_login"] = qr_login
            task = asyncio.create_task(
                _finish_mtproto_qr(context, chat.id, photo_message, qr_login)
            )
            context.application.bot_data["mtproto_qr_task"] = task
        except Exception as exc:
            log.warning("MTProto QR generation failed: %s: %s", type(exc).__name__, str(exc)[:180])
            await msg.reply_text("QR Login မစနိုင်ပါ။ Railway မှာ TG_API_ID / TG_API_HASH ကို စစ်ပါ။")
        return

    try:
        sent = await client.send_code_request(phone)
        context.user_data["mt_phone"] = phone
        context.user_data["mt_phone_code_hash"] = sent.phone_code_hash
        await msg.reply_text(
            "Telegram Login Code ပို့ပြီးပါပြီ။ ဒီ Private Chat ထဲမှာ /mtcode 12345 လို့ပို့ပါ။ "
            "Code ကို တခြားသူနဲ့ မမျှဝေပါနဲ့။"
        )
    except FloodWaitError as exc:
        await msg.reply_text(f"Telegram က ခဏစောင့်ခိုင်းနေပါတယ်။ {exc.seconds} စက္ကန့်နောက်မှ ပြန်စမ်းပါ။")
    except Exception as exc:
        error_name = type(exc).__name__
        log.warning("MTProto code request failed: %s: %s", error_name, str(exc)[:180])
        if error_name == "SendCodeUnavailableError":
            await msg.reply_text(
                "Telegram က ဒီ login နည်းလမ်းအတွက် Code ပို့နိုင်တဲ့ option တွေကို အသုံးပြီးသွားပြီလို့ ပြန်ပေးထားပါတယ်။ "
                "TG_API_ID / TG_API_HASH မှားတာမဟုတ်ပါ။ ထပ်ခါထပ်ခါ မတောင်းပါနဲ့။ "
                "QR Login အတွက် /mtlogin ကို ဖုန်းနံပါတ်မပါဘဲ ပို့ပါ။"
            )
        elif error_name == "AuthRestartError":
            await msg.reply_text("Telegram က Login Request ကို Restart လုပ်ခိုင်းနေပါတယ်။ ခဏစောင့်ပြီး /mtlogin ကို ပြန်စမ်းပါ။")
        else:
            await msg.reply_text("Login Code မတောင်းနိုင်ပါ။ Error: " + error_name)


async def mtproto_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat = update.effective_message, update.effective_chat
    if not chat or chat.type != ChatType.PRIVATE or not await admin_only(update, context):
        return

    client = context.application.bot_data.get("mtproto_client")
    phone = context.user_data.get("mt_phone")
    code_hash = context.user_data.get("mt_phone_code_hash")
    code = "".join(context.args).replace(" ", "")
    try:
        await msg.delete()
    except Exception:
        pass

    if not client or not phone or not code_hash or not code:
        await context.bot.send_message(chat_id=chat.id, text="အရင် /mtlogin +ဖုန်းနံပါတ် လုပ်ပါ။ ပြီးမှ /mtcode 12345 ပို့ပါ။")
        return
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=code_hash)
        context.user_data.pop("mt_phone_code_hash", None)
        context.user_data.pop("mt_phone", None)
        context.application.bot_data.pop("mtproto_2fa_pending", None)
        await context.bot.send_message(chat_id=chat.id, text="Telegram account ချိတ်ဆက်ပြီးပါပြီ။ ✅ /mtstatus နဲ့ စစ်ပါ။")
    except SessionPasswordNeededError:
        context.application.bot_data["mtproto_2fa_pending"] = True
        await context.bot.send_message(chat_id=chat.id, text="Telegram Two-Step Verification ဖွင့်ထားပါတယ်။ /mt2fa သင့်စကားဝှက် လို့ပို့ပါ။ Message ကို ချက်ချင်းဖျက်ပါမယ်။")
    except FloodWaitError as exc:
        await context.bot.send_message(chat_id=chat.id, text=f"Telegram က ခဏစောင့်ခိုင်းနေပါတယ်။ {exc.seconds} စက္ကန့်နောက်မှ ပြန်စမ်းပါ။")
    except Exception as exc:
        log.warning("MTProto code sign-in failed: %s: %s", type(exc).__name__, str(exc)[:180])
        await context.bot.send_message(chat_id=chat.id, text="Login Code မမှန်တော့တာ၊ သက်တမ်းကုန်တာ ဖြစ်နိုင်ပါတယ်။ /mtlogin နဲ့ ပြန်စပါ။")


async def mtproto_2fa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat = update.effective_message, update.effective_chat
    if not chat or chat.type != ChatType.PRIVATE or not await admin_only(update, context):
        return

    client = context.application.bot_data.get("mtproto_client")
    password = " ".join(context.args)
    try:
        await msg.delete()
    except Exception:
        pass

    if not client or not password or not context.application.bot_data.get("mtproto_2fa_pending"):
        await context.bot.send_message(
            chat_id=chat.id,
            text="Two-Step Verification တောင်းထားတဲ့အချိန်မှသာ /mt2fa ကို သုံးနိုင်ပါတယ်။"
        )
        return
    try:
        await client.sign_in(password=password)
        context.application.bot_data.pop("mtproto_2fa_pending", None)
        context.user_data.pop("mt_phone_code_hash", None)
        context.user_data.pop("mt_phone", None)
        await context.bot.send_message(chat_id=chat.id, text="Telegram account ချိတ်ဆက်ပြီးပါပြီ။ ✅ /mtstatus နဲ့ စစ်ပါ။")
    except FloodWaitError as exc:
        await context.bot.send_message(chat_id=chat.id, text=f"Telegram က ခဏစောင့်ခိုင်းနေပါတယ်။ {exc.seconds} စက္ကန့်နောက်မှ ပြန်စမ်းပါ။")
    except Exception as exc:
        log.warning("MTProto 2FA sign-in failed: %s: %s", type(exc).__name__, str(exc)[:180])
        await context.bot.send_message(chat_id=chat.id, text="2-Step Verification Password မမှန်ပါ။ Telegram မှာ ပြန်စစ်ပါ။")


async def mtproto_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat = update.effective_message, update.effective_chat
    if not chat or chat.type != ChatType.PRIVATE or not await admin_only(update, context):
        return
    client = context.application.bot_data.get("mtproto_client")
    if not client:
        await msg.reply_text("MTProto မဖွင့်ရသေးပါ။ TG_API_ID / TG_API_HASH လိုအပ်ပါတယ်။")
        return
    authorized = await client.is_user_authorized()
    await msg.reply_text("Telegram account: " + ("ချိတ်ဆက်ပြီး ✅" if authorized else "မချိတ်ဆက်ရသေးပါ။ /mtlogin ကို ဖုန်းနံပါတ်ပါ/မပါ သုံးနိုင်ပါတယ်။"))


def _notion_text(prop):
    if not prop:
        return ""
    kind = prop.get("type")
    if kind == "title":
        items = prop.get("title", [])
    elif kind == "rich_text":
        items = prop.get("rich_text", [])
    else:
        return ""
    return "".join(item.get("plain_text", "") for item in items)


def export_notion_members_excel(group=None):
    """Export every saved member in the Mention Bot directory, across groups."""
    if not notion:
        raise RuntimeError("NOTION_API_KEY is not configured.")

    headers = [
        "No.", "Name", "NUCS-ID", "Username",
        "Activity %", "Status", "Last Seen", "Synced At",
    ]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Members"
    sheet.append(headers)
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False

    cursor = None
    count = 0
    while True:
        args = {
            "data_source_id": MEMBERS_DATA_SOURCE_ID,
            "page_size": 100,
        }
        if cursor:
            args["start_cursor"] = cursor
        result = notion.data_sources.query(**args)
        for page in result.get("results", []):
            props = page.get("properties", {})
            status_prop = props.get("Status", {}).get("select") or {}
            activity_prop = props.get("Activity %", {}).get("number")
            last_seen = (props.get("Last Seen", {}).get("date") or {}).get("start") or ""
            synced_at = (props.get("Synced At", {}).get("date") or {}).get("start") or ""
            nucs_id = _notion_text(props.get("NUCS -ID")).strip()
            name = _notion_text(props.get("Name")).strip()
            username = _notion_text(props.get("Username")).strip()
            sheet.append([
                count + 1,
                name or "အမည်မသိ",
                nucs_id or "မထည့်ရသေး",
                ("@" + username.lstrip("@")) if username else "—",
                activity_prop if activity_prop is not None else 0,
                status_prop.get("name", "—"),
                last_seen[:10] if last_seen else "—",
                synced_at[:10] if synced_at else "—",
            ])
            count += 1
        if not result.get("has_more"):
            break
        cursor = result.get("next_cursor")

    # A clean, readable Excel table with filters and alternating row bands.
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from openpyxl.styles import Alignment, Font, PatternFill

    if count:
        table = Table(displayName="MentionBotMembers", ref=f"A1:H{count + 1}")
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2",
            showFirstColumn=False,
            showLastColumn=False,
            showRowStripes=True,
            showColumnStripes=False,
        )
        sheet.add_table(table)

    for cell in sheet[1]:
        cell.font = Font(name="Arial", bold=True, color="FFFFFF", size=11)
        cell.fill = PatternFill("solid", fgColor="5B3A82")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 26

    widths = {"A": 8, "B": 34, "C": 20, "D": 22, "E": 14, "F": 14, "G": 16, "H": 16}
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    for row in sheet.iter_rows(min_row=2, max_row=count + 1):
        for cell in row:
            cell.alignment = Alignment(vertical="center")
        row[0].alignment = Alignment(horizontal="center", vertical="center")
        row[2].alignment = Alignment(horizontal="center", vertical="center")
        row[4].alignment = Alignment(horizontal="center", vertical="center")
        row[5].alignment = Alignment(horizontal="center", vertical="center")
        row[6].alignment = Alignment(horizontal="center", vertical="center")
        row[7].alignment = Alignment(horizontal="center", vertical="center")
        row[4].number_format = '0.0"%"'
        sheet.row_dimensions[row[0].row].height = 22

    sheet.auto_filter.ref = f"A1:H{count + 1}"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.orientation = "landscape"
    sheet.print_title_rows = "1:1"

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue(), count

async def members_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return

    chat = update.effective_chat
    target = group_id() or (chat.id if is_group(chat) else None)
    if not target:
        await update.effective_message.reply_text("Group ID မသတ်မှတ်ရသေးပါ။ Group ထဲမှာ /setgroup လုပ်ပါ။")
        return
    if not notion:
        await update.effective_message.reply_text("Notion ချိတ်ဆက်မှု မရှိသေးပါ။")
        return

    status_msg = await update.effective_message.reply_text("📊 Notion Member DB ကို Excel ပြောင်းနေပါတယ်…")
    try:
        file_bytes, count = await asyncio.to_thread(export_notion_members_excel, target)
        if count == 0:
            await status_msg.edit_text("ဒီ Group အတွက် Notion Member DB ထဲမှာ အချက်အလက်မရှိသေးပါ။")
            return
        filename = f"members_{target}.xlsx"
        await context.bot.send_document(
            chat_id=chat.id,
            document=InputFile(io.BytesIO(file_bytes), filename=filename),
            caption=f"🌸 Mention Bot Members · {count} ယောက်",
        )
        await status_msg.delete()
    except Exception as exc:
        log.exception("Member Excel export failed")
        await status_msg.edit_text("Excel ထုတ်မရပါ: " + type(exc).__name__)


async def members_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return

    # Acknowledge the callback immediately so Telegram stops the button spinner.
    try:
        await query.answer("လုပ်ဆောင်နေပါတယ်…")
    except Exception:
        log.exception("Could not acknowledge members callback")

    message = query.message
    if not message:
        log.error("Members callback has no message: %s", query.data)
        return

    log.info("Members callback received: %s from user=%s chat=%s",
             query.data, query.from_user.id if query.from_user else None,
             message.chat_id)
    try:
        allowed = await asyncio.wait_for(admin_only(update, context), timeout=12)
        if not allowed:
            await message.reply_text("Admin only.")
            return

        if query.data == "members:list":
            target = group_id() or (message.chat_id if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) else None)
            if not target:
                await message.reply_text("Group ID မသတ်မှတ်ရသေးပါ။ Group ထဲမှာ /setgroup လုပ်ပါ။")
                return
            rows = db.execute(
                "SELECT uid,name FROM members WHERE chat=? ORDER BY seen DESC LIMIT 60",
                (target,),
            ).fetchall()
            if not rows:
                await message.reply_text("Member list မရှိသေးပါ။ /syncmembers ကို အရင်လုပ်ပါ။")
                return
            lines = [f"👤 {html.escape(name or str(uid))} · <code>{uid}</code>" for uid, name in rows]
            await message.reply_text(
                "🌸 Saved Members (ပထမ 60 ယောက်)\n" + "\n".join(lines),
                parse_mode="HTML",
            )
        elif query.data == "members:all":
            # all_members posts a progress message before doing the slower MTProto scan.
            await all_members(update, context)
        else:
            await message.reply_text("ဒီ button ကို မသိရှိပါ။ /members ကို ပြန်ခေါ်ပါ။")
    except asyncio.TimeoutError:
        await message.reply_text("Admin စစ်ဆေးချိန်ကြာနေပါတယ်။ ခဏနေရင် ပြန်နှိပ်ပါ။")
    except Exception as exc:
        log.exception("Members inline button failed: %s", query.data)
        try:
            await message.reply_text("Button error: " + type(exc).__name__ + "။ /all သို့မဟုတ် /syncmembers နဲ့ စမ်းကြည့်ပါ။")
        except Exception:
            log.exception("Could not send members button error reply")


async def sync_members_only(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    client = context.application.bot_data.get("mtproto_client")
    if not client or not await client.is_user_authorized():
        await update.effective_message.reply_text("Telegram account login လုပ်ထားဖို့လိုပါတယ်။ /mtstatus နဲ့စစ်ပါ။")
        return

    # Discover older groups, then scan every active group instead of the last /setgroup target.
    await discover_bot_groups(context.application)
    group_rows = db.execute(
        "SELECT chat_id,title FROM bot_groups WHERE status='active' ORDER BY title COLLATE NOCASE"
    ).fetchall()
    if not group_rows and is_group(update.effective_chat):
        register_group(update.effective_chat)
        group_rows = [(update.effective_chat.id, update.effective_chat.title or "")]
    if not group_rows:
        await update.effective_message.reply_text("Nova ရှိနေတဲ့ Group မတွေ့သေးပါ။ Bot ကို Group ထဲမှာ message ပို့စေပြီး ပြန်စမ်းပါ။")
        return

    status_msg = await update.effective_message.reply_text(
        f"🌸 Group {len(group_rows)} ခုလုံးရဲ့ member စာရင်းကို ရယူနေပါတယ်…"
    )
    total_members = total_synced = scanned_groups = 0
    failures = []
    for index, group in enumerate(group_rows, start=1):
        target, title = int(group[0]), group[1] or str(group[0])
        try:
            entity = await client.get_entity(target)
            records = []
            async for member in client.iter_participants(entity, limit=100000):
                if getattr(member, "bot", False) or getattr(member, "deleted", False):
                    continue
                first = getattr(member, "first_name", None) or ""
                last = getattr(member, "last_name", None) or ""
                username = getattr(member, "username", None) or ""
                name = " ".join(x for x in (first, last) if x).strip() or username or str(member.id)
                seen_at = datetime.now(timezone.utc).isoformat()
                db.execute(
                    "INSERT INTO members(chat,uid,name,seen) VALUES(?,?,?,?) "
                    "ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name,seen=excluded.seen",
                    (target, member.id, name, seen_at),
                )
                records.append({"id": member.id, "first_name": first, "last_name": last,
                                "username": username, "seen": seen_at})
                if len(records) % 500 == 0:
                    db.commit()
            db.commit()
            total_members += len(records)
            scanned_groups += 1
            if notion and records:
                try:
                    total_synced += await asyncio.to_thread(sync_member_records_to_notion, target, records)
                except Exception as exc:
                    failures.append(f"{title}: Notion {type(exc).__name__}")
                    log.exception("Notion member sync failed for group %s", target)
        except FloodWaitError as exc:
            failures.append(f"{title}: Telegram wait {exc.seconds}s")
        except Exception as exc:
            failures.append(f"{title}: {type(exc).__name__}")
            log.exception("Member scan failed for group %s", target)
        await status_msg.edit_text(
            f"🌸 Group scan {index}/{len(group_rows)} ပြီးပါပြီ။\n"
            f"အောင်မြင်: {scanned_groups} Group · Member {total_members} ယောက်"
        )
    summary = (
        f"ပြီးပါပြီ 🌸\nGroup scan: {scanned_groups}/{len(group_rows)} ခု\n"
        f"Member records: {total_members} ခု\n"
        + (f"Notion sync: {total_synced} ခု\n" if notion else "Notion မချိတ်ထားပါ။ Local DB ထဲသိမ်းပြီးပါပြီ။\n")
    )
    if failures:
        summary += "\nမအောင်မြင်/ကျော်သွားသော Group များ:\n" + "\n".join(f"• {x}" for x in failures[:8])
    await status_msg.edit_text(summary)


async def all_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return
    chat = update.effective_chat
    target = group_id() or (chat.id if is_group(chat) else None)
    if not target:
        await update.effective_message.reply_text("အရင် Group ထဲမှာ /setgroup လုပ်ပါ။")
        return
    if is_group(chat) and update.effective_user:
        save_member(chat, update.effective_user)

    client = context.application.bot_data.get("mtproto_client")
    if not client or not await client.is_user_authorized():
        await update.effective_message.reply_text("Member အားလုံးကို ရယူဖို့ Telegram account login လိုပါတယ်။ Bot private chat မှာ /mtlogin +ဖုန်းနံပါတ် လုပ်ပါ။")
        return

    status_msg = await update.effective_message.reply_text("Group member စာရင်းရယူနေပါတယ်…")
    try:
        entity = await client.get_entity(target)
        count = 0
        member_records = []
        async for member in client.iter_participants(entity, limit=100000):
            if getattr(member, "bot", False) or getattr(member, "deleted", False):
                continue
            first_name = getattr(member, "first_name", None) or ""
            last_name = getattr(member, "last_name", None) or ""
            username = getattr(member, "username", None) or ""
            name = " ".join(x for x in (first_name, last_name) if x).strip()
            name = name or username or "အမည်မသိ Member"
            seen_at = datetime.now(timezone.utc).isoformat()
            db.execute(
                "INSERT INTO members(chat,uid,name,seen) VALUES(?,?,?,?) "
                "ON CONFLICT(chat,uid) DO UPDATE SET name=excluded.name,seen=excluded.seen",
                (target, member.id, name, seen_at)
            )
            member_records.append({
                "id": member.id, "first_name": first_name, "last_name": last_name,
                "username": username, "seen": seen_at,
            })
            count += 1
            if count % 500 == 0:
                db.commit()
        db.commit()
        notion_synced = 0
        notion_error = None
        if notion:
            try:
                notion_synced = await asyncio.to_thread(sync_member_records_to_notion, target, member_records)
            except Exception as exc:
                notion_error = type(exc).__name__
                log.exception("Notion member directory sync failed")
        # Build the mention list only from this live Telegram scan.
        # Keying by Telegram user ID guarantees one mention per account,
        # and avoids stale/duplicate rows from the local member database.
        unique_members = {}
        for record in member_records:
            uid = int(record["id"])
            first = record.get("first_name") or ""
            last = record.get("last_name") or ""
            username = record.get("username") or ""
            name = " ".join(x for x in (first, last) if x).strip() or username or str(uid)
            unique_members[uid] = {"name": name, "username": username}
        rows = sorted(unique_members.items(), key=lambda item: item[1]["name"].casefold())
        if not rows:
            await status_msg.edit_text("ဒီ Group မှာ mention လုပ်နိုင်တဲ့ member မတွေ့ပါ။")
            return
        count = len(rows)
        sync_note = f"Notion ထဲ {notion_synced} ယောက် သိမ်းပြီးပါပြီ။" if not notion_error else f"Notion sync မအောင်မြင်ပါ ({notion_error})။"
        try:
            await status_msg.edit_text(f"Member {count} ယောက်ရရှိပါပြီ။ {sync_note}\nထပ်နေသော User ID များကို ဖယ်ပြီး Mention ပို့နေပါတယ်…")
        except Exception as status_exc:
            # A temporary Telegram Bot API connection failure while updating progress
            # must not turn a successful Telethon participant scan into a false scan error.
            log.warning("Could not update /all progress message; continuing with %s scanned members: %s",
                        count, type(status_exc).__name__)
    except FloodWaitError as exc:
        await status_msg.edit_text(f"Telegram က ခဏစောင့်ခိုင်းနေပါတယ်။ {exc.seconds} စက္ကန့်နောက်မှ ပြန်စမ်းပါ။")
        return
    except Exception as exc:
        log.exception("MTProto participant fetch failed")
        await status_msg.edit_text("Member list မရယူနိုင်ပါ။ User account က Group ထဲဝင်ထားကြောင်း စစ်ပါ။ (" + type(exc).__name__ + ")")
        return

    prefix = html.escape(" ".join(context.args or []) or "Attention everyone!") + "\n\n"
    text = prefix
    sent = 0
    for uid, member_data in rows:
        name = member_data["name"]
        username = member_data["username"]
        display = "@" + username if username else name
        mention = '<a href="tg://user?id=' + str(uid) + '">' + html.escape(display) + '</a> '
        if len(text) + len(mention) > 3800:
            await context.bot.send_message(target, text, parse_mode="HTML")
            sent += 1
            text = ""
            await asyncio.sleep(1.1)
        text += mention
    if text.strip():
        await context.bot.send_message(target, text, parse_mode="HTML")
        sent += 1
    try:
        await status_msg.edit_text(f"ပြီးပါပြီ။ Member {len(rows)} ယောက်ကို Mention လုပ်ပြီးပါပြီ။\nNotion sync: {notion_synced}/{count}" + (f" (Error: {notion_error})" if notion_error else ""))
    except Exception:
        pass

def notion_member_ids_for_group(target_group):
    """Return unique active Telegram user IDs from the existing Mention Bot Members data source."""
    if not notion:
        raise RuntimeError("NOTION_API_KEY is not configured.")
    ids = set()
    cursor = None
    while True:
        args = {
            "data_source_id": MEMBERS_DATA_SOURCE_ID,
            "page_size": 100,
            "filter": {
                "and": [
                    {"property": "Group ID", "number": {"equals": int(target_group)}},
                    {"property": "Status", "select": {"equals": "Active"}},
                ]
            },
        }
        if cursor:
            args["start_cursor"] = cursor
        result = notion.data_sources.query(**args)
        for page in result.get("results", []):
            props = page.get("properties", {})
            value = (props.get("Telegram User ID") or {}).get("number")
            if value is not None:
                ids.add(int(value))
        if not result.get("has_more"):
            break
        cursor = result.get("next_cursor")
    return sorted(ids)


async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update, context):
        await update.effective_message.reply_text("Admin only.")
        return

    source = update.effective_message
    target = group_id() or (source.chat_id if is_group(source.chat) else None)
    if not target:
        await source.reply_text("Setgroup ကို target Group ထဲမှာ အရင်လုပ်ပါ။")
        return

    is_media = bool(source.reply_to_message)
    text = " ".join(context.args).strip()
    if not is_media and not text:
        await source.reply_text(
            "အသုံးပြုပုံ: /broadcast ပို့ချင်တဲ့စာ\n"
            "Media ပို့ရန် media message ကို reply လုပ်ပြီး /broadcast ပို့ပါ။"
        )
        return

    # Send to the configured group first; this remains independent of DM availability.
    try:
        if is_media:
            await context.bot.copy_message(
                chat_id=target,
                from_chat_id=source.chat_id,
                message_id=source.reply_to_message.message_id,
            )
        else:
            await context.bot.send_message(chat_id=target, text=text)
    except Exception as exc:
        log.exception("Group broadcast delivery failed")
        await source.reply_text("Group ထဲကို ပို့မရပါ။ " + type(exc).__name__)
        return

    try:
        recipient_ids = await asyncio.to_thread(notion_member_ids_for_group, target)
    except Exception as exc:
        log.exception("Notion member lookup failed during broadcast")
        await source.reply_text(
            "Group ထဲသို့ ရောက်ပါပြီ။\n"
            "DM မပို့နိုင်သေးပါ — Notion Member DB ဖတ်မရပါ (" + type(exc).__name__ + ")။"
        )
        return

    delivered = 0
    failed = 0
    for user_id in recipient_ids:
        try:
            if is_media:
                await context.bot.copy_message(
                    chat_id=user_id,
                    from_chat_id=source.chat_id,
                    message_id=source.reply_to_message.message_id,
                )
            else:
                await context.bot.send_message(chat_id=user_id, text=text)
            delivered += 1
        except Exception as exc:
            # Telegram only allows a bot to DM users who have opened the bot first.
            # Count blocked/not-started users and continue with the remaining recipients.
            failed += 1
            log.info("Broadcast DM skipped for one member (%s)", type(exc).__name__)
        await asyncio.sleep(0.05)

    await source.reply_text(
        "Group ထဲသို့ ရောက်ပါပြီ။\n"
        f"DM ပို့ပြီး: {delivered} ယောက်\n"
        f"DM မရောက်: {failed} ယောက်"
    )



async def dice_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not is_group(chat):
        await msg.reply_text("🎲 ဒီဂိမ်းကို Group ထဲမှာပဲ ကစားနိုင်ပါတယ်။")
        return

    # /dice N starts a new game and sets the losing number (1-6).
    if context.args:
        if len(context.args) != 1 or not context.args[0].isdigit() or not 1 <= int(context.args[0]) <= 6:
            await msg.reply_text("အသုံးပြုပုံ: /dice 1 မှ 6 အထိ သတ်မှတ်ပါ။ ဥပမာ: /dice 4")
            return
        target = int(context.args[0])
        db.execute(
            "INSERT INTO dice_games(chat_id,target,player1_id,player1_name,player2_id,player2_name,turn_id,active,is_closed,round_no) "
            "VALUES(?,?,?,?,NULL,NULL,?,1,0,1) ON CONFLICT(chat_id) DO UPDATE SET "
            "target=excluded.target,player1_id=excluded.player1_id,player1_name=excluded.player1_name,"
            "player2_id=NULL,player2_name=NULL,turn_id=excluded.turn_id,active=1,is_closed=0,round_no=1",
            (chat.id, target, user.id, user.full_name, user.id)
        )
        db.execute("DELETE FROM dice_players WHERE chat_id=?", (chat.id,))
        db.execute(
            "INSERT INTO dice_players(chat_id,uid,name,joined_order,round_rolled) VALUES(?,?,?,?,0)",
            (chat.id, user.id, user.full_name, 1)
        )
        db.commit()
        await msg.reply_text(
            f"🎲 Dice Challenge စပြီ!\nသတ်မှတ်နံပါတ်: {target}\n"
            f"{user.full_name} ပါဝင်ပြီးပါပြီ။\n"
            "ပါဝင်ချင်သူတွေ /dice လို့ပို့ပါ။ ပါဝင်သူအသစ်ဝင်တာပိတ်ရန် /close ကိုသုံးပါ။"
        )
    else:
        row = db.execute(
            "SELECT target,active,is_closed,round_no FROM dice_games WHERE chat_id=?",
            (chat.id,)
        ).fetchone()
        if not row or not row[1]:
            await msg.reply_text("ဂိမ်းမစရသေးပါ။ /dice 1 မှ 6 အထိ သတ်မှတ်ပြီး စတင်ပါ။")
            return

        target, active, is_closed, round_no = row
        player = db.execute(
            "SELECT joined_order,round_rolled FROM dice_players WHERE chat_id=? AND uid=?",
            (chat.id, user.id)
        ).fetchone()

        if not player:
            if is_closed:
                await msg.reply_text("🔒 ပါဝင်သူအသစ်ဝင်ခွင့် ပိတ်ထားပါပြီ။")
                return
            next_order = db.execute(
                "SELECT COALESCE(MAX(joined_order),0)+1 FROM dice_players WHERE chat_id=?",
                (chat.id,)
            ).fetchone()[0]
            db.execute(
                "INSERT INTO dice_players(chat_id,uid,name,joined_order,round_rolled) VALUES(?,?,?,?,0)",
                (chat.id, user.id, user.full_name, next_order)
            )
            db.commit()
            player = (next_order, 0)
            await context.bot.send_message(
                chat_id=chat.id,
                text=f"👤 {user.full_name} ဂိမ်းထဲဝင်ပါပြီ။"
            )

    row = db.execute(
        "SELECT target,active,round_no FROM dice_games WHERE chat_id=?",
        (chat.id,)
    ).fetchone()
    if not row or not row[1]:
        return
    target, active, round_no = row

    player = db.execute(
        "SELECT round_rolled FROM dice_players WHERE chat_id=? AND uid=?",
        (chat.id, user.id)
    ).fetchone()
    if not player:
        return
    if player[0]:
        # Already rolled this round: silently wait for the remaining players.
        return

    await context.bot.send_chat_action(chat.id, "typing")
    dice_msg = await context.bot.send_dice(chat_id=chat.id, emoji="🎲")
    value = dice_msg.dice.value
    await context.bot.send_message(
        chat_id=chat.id,
        text=f"🎲 {user.full_name} ရလဒ်: {value}\nသတ်မှတ်နံပါတ်: {target}\nRound: {round_no}"
    )

    if value == target:
        db.execute("UPDATE dice_games SET active=0 WHERE chat_id=?", (chat.id,))
        db.commit()
        await context.bot.send_message(
            chat_id=chat.id,
            text=f"💥 {user.full_name} က {target} ကျသွားလို့ ရှုံးပြီ! AI မေးခွန်းဖြေရတော့မယ်။"
        )
        try:
            question = await ask_ai(
                db, chat.id,
                "မြန်မာဘာသာဖြင့် အဖြေရခက်သော ဉာဏ်စမ်း၊ logic သို့မဟုတ် သင်္ချာမေးခွန်း "
                "တစ်ခုတည်း ထုတ်ပေးပါ။ အဖြေမထည့်ပါနှင့်။ တိုတိုနှင့် တိတိကျကျရေးပါ။"
            )
            question = (question or "").strip()
            if question.lower() in {"none", "null", "undefined"}:
                question = ""
        except Exception:
            log.exception("Dice challenge question generation failed")
            question = ""
        if not question:
            question = (
                "မီးခွက် ၃ လုံးကို အပြင်ဘက်ရှိ switch ၃ ခုက ထိန်းချုပ်ထားတယ်။ "
                "အခန်းထဲကို တစ်ကြိမ်သာ ဝင်ခွင့်ရှိရင် switch တစ်ခုစီနဲ့ မီးခွက်တစ်ခုစီ "
                "ဘယ်လိုချိတ်ထားလဲ ဘယ်လိုသိနိုင်မလဲ။"
            )
        await context.bot.send_message(
            chat_id=chat.id,
            text=f"🧠 {user.full_name} အတွက် မေးခွန်း:\n\n{question[:3500]}\n\nဒီ Group ထဲမှာပဲ အဖြေပြန်ပါ။"
        )
        return

    db.execute(
        "UPDATE dice_players SET round_rolled=1 WHERE chat_id=? AND uid=?",
        (chat.id, user.id)
    )
    db.commit()

    remaining = db.execute(
        "SELECT COUNT(*) FROM dice_players WHERE chat_id=? AND round_rolled=0",
        (chat.id,)
    ).fetchone()[0]
    if remaining == 0:
        db.execute(
            "UPDATE dice_players SET round_rolled=0 WHERE chat_id=?",
            (chat.id,)
        )
        db.execute(
            "UPDATE dice_games SET round_no=round_no+1 WHERE chat_id=?",
            (chat.id,)
        )
        db.commit()
        await context.bot.send_message(
            chat_id=chat.id,
            text="🔄 ဒီ Round မှာ အားလုံးလှည့်ပြီးပါပြီ။ နောက် Round စပါပြီ။ အားလုံး /dice နဲ့ ထပ်လှည့်နိုင်ပါပြီ။"
        )


async def close_dice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    if not is_group(chat):
        await msg.reply_text("ဒီ command ကို Group ထဲမှာပဲ သုံးနိုင်ပါတယ်။")
        return
    row = db.execute(
        "SELECT active,is_closed FROM dice_games WHERE chat_id=?",
        (chat.id,)
    ).fetchone()
    if not row or not row[0]:
        await msg.reply_text("လက်ရှိကစားနေတဲ့ Dice ဂိမ်းမရှိသေးပါ။")
        return
    if row[1]:
        await msg.reply_text("🔒 ပါဝင်သူအသစ်ဝင်ခွင့် ပိတ်ပြီးပါပြီ။")
        return
    db.execute("UPDATE dice_games SET is_closed=1 WHERE chat_id=?", (chat.id,))
    db.commit()
    await msg.reply_text("🔒 ကစားသမားအသစ်ဝင်ခွင့် ပိတ်လိုက်ပါပြီ။ ပါဝင်ပြီးသားသူတွေ ဆက်ကစားနိုင်ပါတယ်။")


def split_telegram_text(text: str, limit: int = 3800):
    """Split long AI replies into Telegram-safe chunks without dropping content."""
    text = str(text or "").strip()
    if not text:
        return ["(No response text.)"]

    chunks = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current)
            current = ""
        current += line

    if current:
        chunks.append(current)
    return chunks


async def send_ai_response(bot, chat_id: int, text: str, reply_to_message_id=None):
    """Send every part of a long AI response instead of truncating it."""
    chunks = split_telegram_text(text)
    total = len(chunks)
    for index, chunk in enumerate(chunks, start=1):
        prefix = f"[{index}/{total}] " if total > 1 else ""
        await bot.send_message(
            chat_id=chat_id,
            text=prefix + chunk,
            reply_to_message_id=reply_to_message_id if index == 1 else None,
        )


async def ask(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text("Usage: /ask your question")
        return
    try:
        await context.bot.send_chat_action(update.effective_chat.id, "typing")
        answer = await ask_ai(db, update.effective_chat.id, prompt)
        await send_ai_response(context.bot, update.effective_chat.id, answer, reply_to_message_id=update.effective_message.message_id)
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


def extract_mermaid_diagram(text):
    """Return Mermaid flowchart source only when the message clearly contains one."""
    text = str(text or "").strip()
    fenced = re.search(r"```(?:mermaid)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    candidate = fenced.group(1).strip() if fenced else text
    if not re.match(r"^(?:flowchart|graph)\s+(?:TB|TD|BT|RL|LR)\b", candidate, flags=re.IGNORECASE):
        return None
    if len(candidate) > 12000:
        raise ValueError("Flowchart code is too long (maximum 12,000 characters).")
    return candidate


async def render_mermaid_png(diagram):
    """Render Mermaid source as a PNG using the Mermaid.ink rendering service."""
    import base64
    import zlib

    payload = json.dumps(
        {"code": diagram, "mermaid": {"theme": "default"}},
        ensure_ascii=False,
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(zlib.compress(payload)).decode("ascii").rstrip("=")
    url = "https://mermaid.ink/img/pako:" + encoded + "?type=png"
    async with httpx.AsyncClient(timeout=httpx.Timeout(35.0), follow_redirects=True) as client:
        response = await client.get(url)
        response.raise_for_status()
        image_bytes = response.content
        content_type = (response.headers.get("content-type") or "").lower()
    if not image_bytes.startswith(b"\x89PNG\r\n\x1a\n") or "image/png" not in content_type:
        raise RuntimeError("Diagram renderer did not return a PNG image.")
    if len(image_bytes) > 10 * 1024 * 1024:
        raise RuntimeError("Rendered diagram exceeds Telegram's 10 MB photo limit.")
    return image_bytes


async def ai_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not msg.text or not user or user.is_bot:
        return
    if GROUP_ID and is_group(chat) and group_id() != chat.id:
        return

    prompt = msg.text.strip()
    is_music_request = (
        any(term in prompt.lower() for term in ("annie", "anniemusic", "anne", "အန်နီ"))
        and any(term in prompt.lower() for term in ("သီချင်း", "သချင်း", "သီခ်င္း", "song", "သီချင်းလေး"))
    )
    if is_music_request:
        song = extract_song_request(prompt)
        if not song or song.lower() in {"က", "ကနေ", "ပို့", "ပေး", "တစ်ပုဒ်"}:
            await msg.reply_text("ရတယ် 🎵 ဘယ်သီချင်းနာမည်လဲ? နာမည် ဒါမှမဟုတ် YouTube link ပို့ပေးပါ။")
            return
        try:
            await context.bot.send_chat_action(chat.id, "upload_audio")
            await send_music_track(context.bot, chat.id, song, "တောင်းဆိုမှု")
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 403:
                reply = "Annie API Key ကို စစ်ပေးပါ။"
            elif code == 429:
                reply = "Annie API request limit ပြည့်နေတယ်။ နောက်မှ ထပ်စမ်းပါ။"
            else:
                reply = f"Annie API error ({code})။ နောက်မှ ထပ်စမ်းပါ။"
            await msg.reply_text(reply)
            log.warning("Group AnnieMusic request failed with HTTP %s", code)
        except Exception:
            log.exception("Group AnnieMusic request failed")
            await msg.reply_text("အဲဒီသီချင်းကို အခုမရယူနိုင်သေးဘူး။ နာမည် ဒါမှမဟုတ် YouTube link ပြန်စမ်းပေးပါ။")
        return
    if is_group(chat) and prompt == "🎲":
        await dice_game(update, context)
        return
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

    # Render Mermaid flowcharts as images without changing normal AI message handling.
    try:
        diagram = extract_mermaid_diagram(prompt)
    except ValueError as exc:
        await msg.reply_text(str(exc))
        return
    if diagram:
        try:
            await context.bot.send_chat_action(chat.id, "upload_photo")
            image_bytes = await render_mermaid_png(diagram)
            await msg.reply_photo(
                photo=InputFile(io.BytesIO(image_bytes), filename="stellar-flowchart.png"),
                caption="📊 Flowchart",
            )
        except Exception:
            log.exception("Mermaid flowchart rendering failed")
            await msg.reply_text("Diagram ကို ပုံအဖြစ်ဖန်တီးမရသေးပါ။ Mermaid syntax ကို စစ်ပြီး ပြန်ပို့ပေးပါ။")
        return

    try:
        await context.bot.send_chat_action(chat.id, "typing")
        answer = await ask_ai(db, chat.id, prompt)
        await send_ai_response(context.bot, chat.id, answer)
    except Exception as exc:
        log.exception("AI message failed")
        await context.bot.send_message(chat_id=chat.id, text="AI error: " + str(exc)[:300])


async def new_group_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Auto-register the group and record users Telegram reports as joining."""
    msg, chat = update.effective_message, update.effective_chat
    if not msg or not is_group(chat):
        return
    register_group(chat)
    bot_id = context.bot.id
    for member in (msg.new_chat_members or []):
        if member.id == bot_id:
            register_group(chat, "active")
        else:
            save_member(chat, member)


async def bot_membership_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Track when the bot itself is added to or removed from a group."""
    change = update.my_chat_member
    if not change or not is_group(change.chat):
        return
    new_status = change.new_chat_member
    status = getattr(new_status, "status", "")
    is_member = getattr(new_status, "is_member", status in ("member", "administrator", "creator"))
    if status in ("left", "kicked") or (status == "restricted" and not is_member):
        register_group(change.chat, "inactive")
        db.execute("UPDATE bot_groups SET status='inactive' WHERE chat_id=?", (change.chat.id,))
        db.commit()
        return
    if status in ("member", "administrator", "creator") or is_member:
        register_group(change.chat, "active")


async def _refresh_notion_activity_background(chat_id: int, day: str):
    try:
        rows = await asyncio.to_thread(activity_snapshot, chat_id, day)
        await asyncio.to_thread(update_notion_activity, chat_id, rows)
    except Exception:
        log.exception("Automatic Notion Activity % refresh failed")


async def _save_group_message_background(title: str, body: str):
    try:
        await asyncio.to_thread(create_notion_page, title, body)
    except Exception:
        log.exception("Automatic Notion message save failed")


def record_group_mentions(msg, chat, sender, day):
    """Store @username and user-linked mentions from messages and captions."""
    entities = list(msg.entities or []) + list(msg.caption_entities or [])
    for entity in entities:
        entity_type = str(getattr(entity, "type", ""))
        if entity_type not in ("mention", "text_mention", "mention_name"):
            continue
        try:
            mention_text = msg.parse_entity(entity) or ""
        except Exception:
            mention_text = ""
        target = getattr(entity, "user", None)
        target_uid = getattr(target, "id", None) if target else None
        target_name = ""
        target_username = ""
        if target:
            target_name = getattr(target, "full_name", "") or getattr(target, "first_name", "") or ""
            target_username = getattr(target, "username", "") or ""
        elif mention_text.startswith("@"):
            target_username = mention_text[1:].strip()
            target_name = "@" + target_username
        created_at = msg.date
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        db.execute(
            """INSERT INTO group_mention_activity(
                chat_id,message_id,day,sender_uid,sender_name,target_uid,target_name,
                target_username,mention_type,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (chat.id, msg.message_id, day, sender.id,
             sender.full_name or sender.username or str(sender.id),
             target_uid, target_name, target_username, entity_type,
             created_at.astimezone(timezone.utc).isoformat()),
        )


async def group_activity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not msg or not is_group(chat) or not user or user.is_bot:
        return
    save_member(chat, user)
    if AUTO_REACT:
        try:
            await context.bot.set_message_reaction(chat.id, msg.message_id, [ReactionTypeEmoji(EMOJI)])
        except Exception as exc:
            log.debug("Reaction unavailable: %s", exc)

    if (msg.text or msg.caption or "").startswith("/"):
        return

    day = datetime.now(MUSIC_TIMEZONE).date().isoformat()
    # Dashboard activity tracking is always on and is independent of Notion auto-save.
    db.execute(
        "INSERT INTO activity_counts(chat,uid,day,name,message_count) VALUES(?,?,?,?,1) "
        "ON CONFLICT(chat,uid,day) DO UPDATE SET name=excluded.name,message_count=activity_counts.message_count+1",
        (chat.id, user.id, day, user.full_name or user.username or "အမည်မသိ Member"),
    )
    record_group_mentions(msg, chat, user, day)
    db.commit()

    # Preserve the existing opt-in behavior for Notion Activity % and message copying.
    if not auto_save_enabled() or not notion or not MEMBERS_DATA_SOURCE_ID:
        return
    now_ts = datetime.now(timezone.utc).timestamp()
    if now_ts - last_activity_refresh.get(chat.id, 0) >= 60:
        last_activity_refresh[chat.id] = now_ts
        context.application.create_task(
            _refresh_notion_activity_background(chat.id, day),
            update=update,
            name="notion-activity-refresh",
        )

    if DATABASE_ID or DATA_SOURCE_ID or PARENT_PAGE_ID:
        body = (
            "Group: " + str(chat.title or chat.id)
            + "\\nSender: " + user.full_name
            + "\\nDate: " + msg.date.isoformat()
            + "\\n\\n" + message_text(msg)
        )
        context.application.create_task(
            _save_group_message_background(
                "Group message - " + user.full_name + " - " + str(msg.message_id),
                body,
            ),
            update=update,
            name="notion-group-message-save",
        )


def main():
    app = Application.builder().concurrent_updates(16).token(TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("autosave", auto_save_command))
    app.add_handler(CommandHandler("activity", activity_command))
    app.add_handler(CommandHandler("setgroup", setgroup))
    app.add_handler(CommandHandler("dice", dice_game))
    app.add_handler(CommandHandler("close", close_dice))
    app.add_handler(CommandHandler("roll", dice_game))
    app.add_handler(CommandHandler("ask", ask))
    app.add_handler(CommandHandler("song", requested_song))
    app.add_handler(CommandHandler("poll", create_poll))
    app.add_handler(CommandHandler("notion", search_notion))
    app.add_handler(CommandHandler("publish", publish))
    app.add_handler(CommandHandler("save", save_reply))
    app.add_handler(CommandHandler("all", all_members))
    app.add_handler(CommandHandler("members", members_menu))
    app.add_handler(CommandHandler("syncmembers", sync_members_only))
    app.add_handler(CallbackQueryHandler(members_button, pattern=r"^members:(list|all)$"))
    app.add_handler(CommandHandler("mtlogin", mtproto_login))
    app.add_handler(CommandHandler("mtcode", mtproto_code))
    app.add_handler(CommandHandler("mt2fa", mtproto_2fa))
    app.add_handler(CommandHandler("mtstatus", mtproto_status))
    app.add_handler(CommandHandler("broadcast", broadcast))
    app.add_handler(ChatMemberHandler(bot_membership_update, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_group_members))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_message), group=-1)
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, group_activity))
    start_bridge_server()
    log.info("Notion Telegram Group Bot starting")
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
