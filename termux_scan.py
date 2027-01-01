#!/usr/bin/env python
"""Scan every active group registered by the Nova Telegram bot and sync members to D1.

The group list comes from Nova's bot_groups table, not from a manual username
or the Telegram user's unrelated group list. The Telegram user must also belong
to each group to enumerate its participants through MTProto.
"""
import argparse
import asyncio
import getpass
import hashlib
import hmac
import json
import os
import time
import uuid
from pathlib import Path

import httpx
from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl.types import Channel, Chat

DEFAULT_WORKER = "https://nova-team.yoko80415.workers.dev"


def signed_headers(secret: str, body: str) -> dict:
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Nova-Scan-Timestamp": timestamp,
        "X-Nova-Scan-Signature": digest,
    }


def group_chat_id(entity) -> int:
    if isinstance(entity, Channel) and getattr(entity, "megagroup", False):
        return int(f"-100{entity.id}")
    if isinstance(entity, Channel):
        raise ValueError("Broadcast Channel is not a group.")
    if isinstance(entity, Chat):
        return -int(entity.id)
    raise ValueError("Not a Telegram group.")


def telethon_group_record(entity) -> dict:
    return {
        "chat_id": group_chat_id(entity),
        "title": str(getattr(entity, "title", "") or ""),
        "type": "supergroup" if isinstance(entity, Channel) else "group",
        "username": str(getattr(entity, "username", "") or ""),
    }


def load_scan_config() -> dict:
    """Load API credentials from a private local config; prompt and persist once."""
    config_path = Path(
        os.getenv("NOVA_CONFIG_PATH", str(Path.home() / ".config" / "nova" / "config.json"))
    )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        config_path.parent.chmod(0o700)
    except OSError:
        pass

    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                raise ValueError("config root must be an object")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError(
                f"Nova local config cannot be read ({config_path}). Keep a backup and repair this file; do not delete the Telegram session."
            ) from exc
    else:
        config = {}

    prompts = (
        ("TG_API_ID", "TG_API_ID: ", False),
        ("TG_API_HASH", "TG_API_HASH (hidden): ", True),
        ("NOVA_SCAN_SECRET", "NOVA_SCAN_SECRET (hidden): ", True),
    )
    for key, prompt, hidden in prompts:
        value = os.getenv(key) or config.get(key)
        if not value:
            value = getpass.getpass(prompt) if hidden else input(prompt).strip()
        value = str(value).strip()
        if not value:
            raise RuntimeError(f"{key} မထည့်ရသေးပါ။ ပြန်စမ်းပါ။")
        config[key] = value

    if not str(config["TG_API_ID"]).isdigit() or len(config["NOVA_SCAN_SECRET"]) < 32:
        raise RuntimeError("TG_API_ID မှန်ကန်ရမယ်၊ NOVA_SCAN_SECRET က အနည်းဆုံး 32 characters ရှိရမယ်။")

    # Write atomically and restrict access to this Android app user only.
    temp_path = config_path.with_suffix(config_path.suffix + ".tmp")
    fd = os.open(str(temp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config, handle, ensure_ascii=False)
            handle.write("\\n")
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, config_path)
        os.chmod(config_path, 0o600)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    print(f"Nova API config saved securely: {config_path}")
    return config


async def login(client: TelegramClient) -> None:
    """Log in once, explicitly preserving Telegram's one-time code hash.

    A 2FA password is requested only when Telegram explicitly says that the
    account has two-step verification enabled. An empty password is never
    submitted to Telethon because that produces a misleading ValueError.
    """
    await client.connect()
    if await client.is_user_authorized():
        print("Telegram User Session: authorized")
        return

    phone = input("Telegram phone (+country code): ").strip()
    if not phone:
        raise RuntimeError("ဖုန်းနံပါတ် မထည့်ရသေးပါ။ +country code နဲ့ ပြန်စပါ။")

    sent_code = await client.send_code_request(phone)
    phone_code_hash = getattr(sent_code, "phone_code_hash", None)
    if not phone_code_hash:
        raise RuntimeError("Telegram က login code hash မပေးခဲ့ပါ။ Code အသစ်တောင်းပြီး ပြန်စမ်းပါ။")

    code = input("Telegram login code: ").strip().replace(" ", "")
    if not code:
        raise RuntimeError("Telegram login code မထည့်ရသေးပါ။ Code အသစ်တောင်းပြီး ပြန်စမ်းပါ။")

    try:
        await client.sign_in(
            phone=phone,
            code=code,
            phone_code_hash=phone_code_hash,
        )
    except SessionPasswordNeededError:
        password = getpass.getpass("Telegram 2FA password (hidden): ")
        if not password:
            raise RuntimeError(
                "Telegram က ဒီအကောင့်အတွက် Two-Step Verification password လိုအပ်တယ်လို့ "
                "အတည်ပြုထားပါတယ်။ 2FA password မရှိ/မသိရင် ဒီနေရာမှာ ကျော်လို့မရပါ။ "
                "Telegram Settings > Privacy and Security > Two-Step Verification မှာ "
                "အခြေအနေကို စစ်ဆေးပါ။"
            ) from None
        try:
            await client.sign_in(password=password)
        except PasswordHashInvalidError:
            raise RuntimeError("Telegram 2FA password မမှန်ပါ။ Password ကို စစ်ပြီးမှ ပြန်စမ်းပါ။") from None
    except PhoneCodeInvalidError:
        raise RuntimeError("Telegram login code မမှန်ပါ။ Code အသစ်တောင်းပြီး ချက်ချင်းထည့်ပါ။") from None
    except PhoneCodeExpiredError:
        raise RuntimeError("Telegram login code သက်တမ်းကုန်သွားပါပြီ။ Code အသစ်တောင်းပါ။") from None
    except PhoneNumberInvalidError:
        raise RuntimeError("Telegram ဖုန်းနံပါတ် format မမှန်ပါ။ Country code ပါအောင် စစ်ပါ။") from None

    print("Telegram User Session: login successful")


async def fetch_bot_groups(http, worker_url: str, secret: str) -> list:
    body = "{}"
    response = await http.post(
        worker_url + "/bridge/mtproto-scan/groups",
        content=body.encode("utf-8"),
        headers=signed_headers(secret, body),
    )
    if response.status_code != 200:
        raise RuntimeError(f"Nova group list failed ({response.status_code}): {response.text[:300]}")
    data = response.json()
    if not data.get("ok") or not isinstance(data.get("groups"), list):
        raise RuntimeError("Nova did not return a valid bot group list.")
    return data["groups"]


async def send_batch(http, worker_url, secret, group, members, scan_id):
    payload = {"scan_id": scan_id, "group": group, "members": members}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    response = await http.post(
        worker_url + "/bridge/mtproto-scan",
        content=body.encode("utf-8"),
        headers=signed_headers(secret, body),
    )
    if response.status_code != 200:
        raise RuntimeError(f"Nova sync failed ({response.status_code}): {response.text[:300]}")
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Nova sync rejected the batch: " + str(result)[:300])


async def scan_one_group(client, http, worker_url, secret, entity, record):
    title = record.get("title") or str(record["chat_id"])
    while True:
        scan_id = str(uuid.uuid4())
        total = 0
        batch = []
        try:
            print(f"\nScanning: {title} ({record['chat_id']})")
            async for user in client.iter_participants(entity):
                if getattr(user, "bot", False) or getattr(user, "deleted", False):
                    continue
                first = str(getattr(user, "first_name", "") or "")
                last = str(getattr(user, "last_name", "") or "")
                username = str(getattr(user, "username", "") or "")
                batch.append({
                    "user_id": int(user.id),
                    "name": " ".join(x for x in (first, last) if x) or username or str(user.id),
                    "first_name": first,
                    "last_name": last,
                    "username": username,
                })
                if len(batch) >= 100:
                    await send_batch(http, worker_url, secret, record, batch, scan_id)
                    total += len(batch)
                    print(f"  Synced {total} members...")
                    batch = []
            if batch:
                await send_batch(http, worker_url, secret, record, batch, scan_id)
                total += len(batch)
            print(f"  Complete: {total} human members synced.")
            return total, None
        except FloodWaitError as exc:
            wait_seconds = int(exc.seconds) + 2
            print(f"  Telegram FloodWait: {wait_seconds}s; waiting before retry.")
            await asyncio.sleep(wait_seconds)
        except Exception as exc:
            print(f"  Group scan failed: {type(exc).__name__}: {exc}")
            return total, str(exc)


async def scan(args) -> None:
    config = load_scan_config()
    api_id_raw = config["TG_API_ID"]
    api_hash = config["TG_API_HASH"]
    scan_secret = config["NOVA_SCAN_SECRET"]
    worker_url = (os.getenv("NOVA_WORKER_URL") or args.worker).rstrip("/")

    session_dir = Path(os.getenv("NOVA_SESSION_DIR", str(Path.home() / ".config" / "nova")))
    session_dir.mkdir(parents=True, exist_ok=True)
    try:
        session_dir.chmod(0o700)
    except OSError:
        pass
    session_path = session_dir / "telethon_user"
    client = TelegramClient(str(session_path), int(api_id_raw), api_hash)
    try:
        await login(client)
        async with httpx.AsyncClient(timeout=45.0) as http:
            bot_groups = await fetch_bot_groups(http, worker_url, scan_secret)
            if not bot_groups:
                print("Nova Bot မှတ်တမ်းထဲမှာ Active Group မရှိသေးပါ။ Bot ကို Group ထဲထည့်ပြီး update တစ်ခုဝင်လာတာ စောင့်ပါ။")
                return
            print(f"Nova Bot ထည့်ထားသော Active Group: {len(bot_groups)} ခု")
            dialogs_by_id = {}
            async for dialog in client.iter_dialogs():
                try:
                    record = telethon_group_record(dialog.entity)
                    dialogs_by_id[record["chat_id"]] = (dialog.entity, record)
                except ValueError:
                    continue

            if args.list_groups:
                for index, group in enumerate(bot_groups, 1):
                    access = "MTProto access ရှိ" if int(group["chat_id"]) in dialogs_by_id else "User Account က Group ထဲမရှိ/Access မရှိ"
                    print(f"{index}. {group.get('title') or group['chat_id']} | {group['chat_id']} | {access}")
                return

            results = []
            for group in bot_groups:
                chat_id = int(group["chat_id"])
                match = dialogs_by_id.get(chat_id)
                title = group.get("title") or str(chat_id)
                if not match:
                    error = "MTProto User Account သည် ဒီ Bot Group ထဲတွင် မရှိပါ သို့မဟုတ် access မရပါ။"
                    print(f"\nSkipped: {title} — {error}")
                    results.append((title, 0, error))
                    continue
                entity, telethon_record = match
                record = {
                    "chat_id": chat_id,
                    "title": group.get("title") or telethon_record["title"],
                    "type": group.get("type") or telethon_record["type"],
                    "username": group.get("username") or telethon_record["username"],
                }
                total, error = await scan_one_group(client, http, worker_url, scan_secret, entity, record)
                results.append((title, total, error))

        print("\n========== NOVA BOT GROUP SCAN SUMMARY ==========")
        for title, total, error in results:
            state = f"SKIPPED/FAILED: {error}" if error else f"{total} members synced"
            print(f"- {title}: {state}")
        completed = sum(1 for _, _, error in results if not error)
        print(f"Completed: {completed}/{len(results)} bot groups")
    finally:
        await client.disconnect()
        session_file = Path(str(session_path) + ".session")
        if session_file.exists():
            try:
                session_file.chmod(0o600)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Automatically scan all groups registered by the Nova bot")
    parser.add_argument("--list-groups", action="store_true", help="List bot-registered groups and MTProto access without scanning")
    parser.add_argument("--worker", default=DEFAULT_WORKER, help="Nova Cloudflare Worker base URL")
    args = parser.parse_args()
    try:
        asyncio.run(scan(args))
    except KeyboardInterrupt:
        print("\nScan stopped by user.")
    except Exception as exc:
        raise SystemExit(f"Scan failed: {type(exc).__name__}: {exc}") from exc


if __name__ == "__main__":
    main()
