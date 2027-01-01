#!/usr/bin/env python
"""Scan one or many Telegram groups with Telethon and sync members to Nova D1.

The script only runs a Telegram user client. It never starts Bot API polling.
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


def group_chat_id(entity) -> int:
    if isinstance(entity, Channel) and getattr(entity, "megagroup", False):
        return int(f"-100{entity.id}")
    if isinstance(entity, Channel):
        raise ValueError("Broadcast Channel မဟုတ်ဘဲ Group/Supergroup ကို ရွေးပါ။")
    if isinstance(entity, Chat):
        return -int(entity.id)
    raise ValueError("ဒီ Telegram entity က Group/Supergroup မဟုတ်ပါ။")


def group_record(entity) -> dict:
    return {
        "chat_id": group_chat_id(entity),
        "title": str(getattr(entity, "title", "") or ""),
        "type": "supergroup" if isinstance(entity, Channel) else "group",
        "username": str(getattr(entity, "username", "") or ""),
    }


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


async def list_groups(client: TelegramClient) -> list:
    groups = []
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        try:
            record = group_record(entity)
        except ValueError:
            continue
        groups.append((dialog, entity, record))
    return groups


def choose_groups(groups: list, args) -> list:
    if args.list_groups:
        return []
    if args.all_groups:
        return groups
    if args.group:
        chosen = []
        for query in args.group:
            match = None
            for item in groups:
                dialog, entity, record = item
                if query.lstrip("@").lower() in {
                    str(record["username"]).lower(),
                    str(record["chat_id"]),
                    str(getattr(entity, "id", "")),
                    str(record["title"]).lower(),
                }:
                    match = item
                    break
            if match is None:
                raise ValueError(f"သင့် Group စာရင်းထဲမှာ မတွေ့ပါ: {query}")
            if match not in chosen:
                chosen.append(match)
        return chosen

    print("\nသင့် Telegram Account ဝင်ထားတဲ့ Group / Supergroup များ:")
    for i, (dialog, entity, record) in enumerate(groups, 1):
        username = f" (@{record['username']})" if record["username"] else ""
        print(f"{i}. {record['title'] or 'Untitled'}{username} | ID: {record['chat_id']}")
    print("\nရွေးချယ်ရန်: all = အားလုံး၊ ဥပမာ 1,3,4 = ရွေးထားသည့် Group များ")
    answer = input("Your selection: ").strip().lower()
    if answer in {"all", "a", "*"}:
        return groups
    indexes = []
    for part in answer.split(","):
        part = part.strip()
        if not part.isdigit() or not 1 <= int(part) <= len(groups):
            raise ValueError(f"ရွေးချယ်မှု မမှန်ပါ: {part}")
        indexes.append(int(part) - 1)
    return [groups[i] for i in dict.fromkeys(indexes)]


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
    title = record["title"] or str(record["chat_id"])
    # Upserts are idempotent, so a FloodWait restart does not duplicate members.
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
            print(f"  Telegram FloodWait: {wait_seconds}s စောင့်ပြီး ဒီ Group ကို ပြန်စမယ်။")
            await asyncio.sleep(wait_seconds)
        except Exception as exc:
            print(f"  Group scan failed: {type(exc).__name__}: {exc}")
            return total, str(exc)


async def scan(args) -> None:
    api_id_raw = os.getenv("TG_API_ID") or input("TG_API_ID: ").strip()
    api_hash = os.getenv("TG_API_HASH") or getpass.getpass("TG_API_HASH (hidden): ")
    scan_secret = os.getenv("NOVA_SCAN_SECRET") or getpass.getpass("NOVA_SCAN_SECRET (hidden): ")
    worker_url = (os.getenv("NOVA_WORKER_URL") or args.worker).rstrip("/")
    if not api_id_raw.isdigit() or not api_hash or len(scan_secret) < 32:
        raise SystemExit("TG_API_ID, TG_API_HASH နဲ့ အနည်းဆုံး 32-character NOVA_SCAN_SECRET လိုအပ်ပါတယ်။")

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
        groups = await list_groups(client)
        if not groups:
            print("Telegram Account မှာ Scan လုပ်နိုင်တဲ့ Group / Supergroup မတွေ့ပါ။")
            return
        print(f"တွေ့ရှိသော Group / Supergroup: {len(groups)} ခု")
        if args.list_groups:
            for i, (dialog, entity, record) in enumerate(groups, 1):
                username = f" (@{record['username']})" if record["username"] else ""
                print(f"{i}. {record['title'] or 'Untitled'}{username} | ID: {record['chat_id']}")
            return
        selected = choose_groups(groups, args)
        if not selected:
            print("Group မရွေးထားပါ။")
            return
        print(f"ရွေးထားသော Group: {len(selected)} ခု")
        results = []
        async with httpx.AsyncClient(timeout=30.0) as http:
            for dialog, entity, record in selected:
                total, error = await scan_one_group(client, http, worker_url, scan_secret, entity, record)
                results.append((record["title"] or str(record["chat_id"]), total, error))
        print("\n========== NOVA SCAN SUMMARY ==========")
        for title, total, error in results:
            state = f"FAILED: {error}" if error else f"{total} members synced"
            print(f"- {title}: {state}")
        print(f"ပြီးဆုံး: {sum(1 for _, _, e in results if not e)}/{len(results)} groups")
    finally:
        await client.disconnect()
        session_file = Path(str(session_path) + ".session")
        if session_file.exists():
            try:
                session_file.chmod(0o600)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Nova Telethon multi-group member scanner")
    parser.add_argument("--group", action="append", help="Group username, title, or ID; repeat for multiple groups")
    parser.add_argument("--all-groups", action="store_true", help="Scan every joined group/supergroup")
    parser.add_argument("--list-groups", action="store_true", help="List joined groups without scanning")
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
