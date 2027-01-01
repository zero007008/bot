#!/usr/bin/env python3
"""Export the already-authorized local Telethon session to a private file.

The session string is never printed. Copy it from the local file directly into
the GitHub repository Actions secret named TG_SESSION_STRING.
"""
import asyncio
import json
import os
from pathlib import Path

from telethon import TelegramClient
from telethon.sessions import StringSession

async def main():
    config_dir = Path.home() / ".config" / "nova"
    config_path = config_dir / "config.json"
    session_path = config_dir / "telethon_user"
    if not config_path.exists():
        raise SystemExit("Nova local config not found. Run termux_scan.py once first.")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    client = TelegramClient(
        str(session_path),
        int(config["TG_API_ID"]),
        str(config["TG_API_HASH"]),
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise SystemExit("The local Telegram session is not authorized; do not export it.")
        value = StringSession.save(client.session)
        if not value:
            raise SystemExit("Telethon did not produce a StringSession.")
        output = config_dir / "github_actions_secrets.txt"
        secret_lines = [
            "TG_API_ID=" + str(config["TG_API_ID"]),
            "TG_API_HASH=" + str(config["TG_API_HASH"]),
            "TG_SESSION_STRING=" + value,
            "NOVA_SCAN_SECRET=" + str(config["NOVA_SCAN_SECRET"]),
        ]
        temporary = output.with_suffix(".tmp")
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(secret_lines) + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, output)
        os.chmod(output, 0o600)
        print("Session export complete.")
        print(f"Private local file: {output}")
        print("Copy each value into the matching GitHub Actions repository secret.")
        print("Never paste the session string into ChatGPT, Telegram, or a GitHub commit.")
    finally:
        await client.disconnect()

if __name__ == "__main__":
    asyncio.run(main())
