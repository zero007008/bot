#!/usr/bin/env python
"""Run a Telethon full-member scan from Termux and sync batches to Nova D1.

Secrets are requested interactively and are not written to shell history.
The Telethon session is stored locally under ~/.config/nova/ by default.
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
from telethon.errors import FloodWaitError, SessionPasswordNeededError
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


def bot_api_chat_id(entity) -> int:
    if isinstance(entity, Channel) and getattr(entity, "megagroup", False):
        return int(f"-100{entity.id}")
    if isinstance(entity, Channel):
        raise ValueError("Broadcast Channel ကို မဟုတ်ဘဲ Group/Supergroup ကို ရွေးပါ။")
    if isinstance(entity, Chat):
        return -int(entity.id)
    raise ValueError("ဒီ Telegram entity က Group/Supergroup မဟုတ်ပါ။")


async def login(client: TelegramClient) -> None:
    await client.connect()
    if await client.is_user_authorized():
        print("Telegram User Session: authorized")
        return
    phone = input("Telegram phone (+country code): ").strip()
    await client.send_code_request(phone)
    code = input("Telegram login code: ").strip().replace(" ", "")
    try:
        await client.sign_in(phone=phone, code=code)
    except SessionPasswordNeededError:
        password = getpass.getpass("Telegram 2FA password (hidden): ")
        await client.sign_in(password=password)
    print("Telegram User Session: login successful")


async def scan(args) -> None:
    api_id_raw = os.getenv("TG_API_ID") or input("TG_API_ID: ").strip()
    api_hash = os.getenv("TG_API_HASH") or getpass.getpass("TG_API_HASH (hidden): ")
    scan_secret = os.getenv("NOVA_SCAN_SECRET") or getpass.getpass("NOVA_SCAN_SECRET (hidden): ")
    worker_url = (os.getenv("NOVA_WORKER_URL") or args.worker).rstrip("/")
    if not api_id_raw.isdigit() or not api_hash or not scan_secret:
        raise SystemExit("TG_API_ID, TG_API_HASH နဲ့ NOVA_SCAN_SECRET လိုအပ်ပါတယ်။")
    api_id = int(api_id_raw)
    session_dir = Path(os.getenv("NOVA_SESSION_DIR", str(Path.home() / ".config" / "nova")))
    session_dir.mkdir(parents=True, exist_ok=True)
    try:
        session_dir.chmod(0o700)
    except OSError:
        pass
    try:
        session_dir.chmod(0o700)
    except OSError:
        pass
    session_path = session_dir / "telethon_user"
    client = TelegramClient(str(session_path), api_id, api_hash)
    scan_id = str(uuid.uuid4())
    try:
        await login(client)
        entity = await client.get_entity(args.group)
        chat_id = bot_api_chat_id(entity)
        group = {
            "chat_id": chat_id,
            "title": str(getattr(entity, "title", "") or ""),
            "type": "supergroup" if isinstance(entity, Channel) else "group",
            "username": str(getattr(entity, "username", "") or ""),
        }
        print(f"Scanning: {group['title'] or args.group} ({chat_id})")
        batch = []
        total = 0
        async with httpx.AsyncClient(timeout=30.0) as http:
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
                    await send_batch(http, worker_url, scan_secret, group, batch, scan_id)
                    total += len(batch)
                    print(f"Synced {total} members...")
                    batch = []
            if batch:
                await send_batch(http, worker_url, scan_secret, group, batch, scan_id)
                total += len(batch)
        print(f"Scan complete. {total} human members synced to Nova D1.")
    except FloodWaitError as exc:
        print(f"Telegram FloodWait: wait {exc.seconds} seconds, then run the scan again.")
        raise
    finally:
        await client.disconnect()
        session_file = Path(str(session_path) + ".session")
        if session_file.exists():
            try:
                session_file.chmod(0o600)
            except OSError:
                pass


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


def main():
    parser = argparse.ArgumentParser(description="Nova Telethon full member scan")
    parser.add_argument("--group", required=True, help="Group username, invite-resolved entity, or numeric ID")
    parser.add_argument("--worker", default=DEFAULT_WORKER, help="Nova Cloudflare Worker base URL")
    args = parser.parse_args()
    try:
        asyncio.run(scan(args))
    except KeyboardInterrupt:
        print("Scan stopped by user. Run it again to continue a fresh scan.")
    except Exception as exc:
        raise SystemExit(f"Scan failed: {type(exc).__name__}: {exc}") from exc


if __name__ == "__main__":
    main()
