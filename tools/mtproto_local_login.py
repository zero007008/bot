#!/usr/bin/env python3
"""Create a Telethon session locally on Android and transfer it to the owner's Railway bot."""

import asyncio
import getpass
import json
import urllib.parse
import urllib.request

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

DEFAULT_ENDPOINT = "https://redoom-bot-production.up.railway.app/bridge/mtproto-session"


def upload_session(endpoint: str, bridge_key: str, session_value: str) -> dict:
    body = urllib.parse.urlencode({"session": session_value}).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Bridge-Key": bridge_key,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.loads(response.read().decode("utf-8"))


async def main() -> None:
    print("\nTelethon local login — code/password stay on this phone.\n")
    api_id = int(input("TG_API_ID: ").strip())
    api_hash = getpass.getpass("TG_API_HASH (hidden): ").strip()
    phone = input("Telegram phone (+country code): ").strip()
    endpoint = input(f"Railway endpoint [{DEFAULT_ENDPOINT}]: ").strip() or DEFAULT_ENDPOINT
    bridge_key = getpass.getpass("Railway BRIDGE_API_KEY (hidden): ").strip()

    if not api_id or not api_hash or not phone or not bridge_key:
        raise SystemExit("Missing required value. Nothing was uploaded.")

    client = TelegramClient(StringSession(), api_id, api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            sent = await client.send_code_request(phone)
            print("\nTelegram က ပို့တဲ့ Login Code ကို ဒီ Termux ထဲမှာပဲ ထည့်ပါ။ Bot ဆီ မပို့ပါနဲ့။")
            code = getpass.getpass("Telegram login code (hidden): ").strip().replace(" ", "")
            try:
                await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
            except SessionPasswordNeededError:
                password = getpass.getpass("Telegram Two-Step Verification password (hidden): ")
                await client.sign_in(password=password)

        if not await client.is_user_authorized():
            raise RuntimeError("Telegram did not authorize this local session.")

        session_value = client.session.save()
        if not session_value:
            raise RuntimeError("Telethon returned an empty session.")

        print("\nTelegram login verified locally. Uploading session securely to Railway…")
        result = await asyncio.to_thread(upload_session, endpoint, bridge_key, session_value)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "Railway rejected the session import."))
        print("\nSUCCESS: Session saved to Railway persistent storage.")
        print("Next: restart the Redoom Bot service, then send /mtstatus to the bot.")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
