#!/usr/bin/env python3
"""GitHub Actions MTProto scanner for groups registered by Nova."""
import asyncio, hashlib, hmac, json, os, sys, time, uuid
import httpx
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.types import Channel, Chat

DEFAULT_WORKER = "https://nova-team.yoko80415.workers.dev"

def required_env(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing GitHub Actions secret: {name}")
    return value

def signed_headers(secret, body):
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    return {"Content-Type":"application/json","X-Nova-Scan-Timestamp":timestamp,"X-Nova-Scan-Signature":digest}

def group_chat_id(entity):
    if isinstance(entity, Channel) and getattr(entity, "megagroup", False):
        return int(f"-100{entity.id}")
    if isinstance(entity, Channel):
        raise ValueError("Broadcast Channel is not a group.")
    if isinstance(entity, Chat):
        return -int(entity.id)
    raise ValueError("Not a Telegram group.")

async def post_signed(http, worker_url, secret, path, payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",",":"))
    response = await http.post(worker_url+path, content=body.encode("utf-8"), headers=signed_headers(secret,body))
    if response.status_code != 200:
        raise RuntimeError(f"Nova {path} failed ({response.status_code}): {response.text[:300]}")
    data=response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Nova rejected {path}: {str(data)[:300]}")
    return data

async def get_pending(http, worker_url, secret):
    data=await post_signed(http,worker_url,secret,"/bridge/mtproto-scan/pending",{})
    if not isinstance(data.get("groups"),list):
        raise RuntimeError("Nova returned an invalid pending-scan list.")
    return data["groups"]

async def report_result(http, worker_url, secret, group_id, success, error=""):
    await post_signed(http,worker_url,secret,"/bridge/mtproto-scan/result",
        {"group_id":int(group_id),"success":bool(success),"error":str(error)[:500]})

async def send_batch(http, worker_url, secret, group, members, scan_id):
    await post_signed(http,worker_url,secret,"/bridge/mtproto-scan",
        {"scan_id":scan_id,"group":group,"members":members})

async def scan_group(client,http,worker_url,secret,entity,group):
    scan_id=str(uuid.uuid4()); total=0; batch=[]
    async for user in client.iter_participants(entity):
        if getattr(user,"bot",False) or getattr(user,"deleted",False): continue
        first=str(getattr(user,"first_name","") or "")
        last=str(getattr(user,"last_name","") or "")
        username=str(getattr(user,"username","") or "")
        batch.append({"user_id":int(user.id),"name":" ".join(x for x in (first,last) if x) or username or str(user.id),
            "first_name":first,"last_name":last,"username":username})
        if len(batch)>=100:
            await send_batch(http,worker_url,secret,group,batch,scan_id)
            total+=len(batch); print(f"  Synced {total} members..."); batch=[]
    if batch:
        await send_batch(http,worker_url,secret,group,batch,scan_id); total+=len(batch)
    return total

async def run():
    api_id=int(required_env("TG_API_ID")); api_hash=required_env("TG_API_HASH")
    session_string=required_env("TG_SESSION_STRING"); scan_secret=required_env("NOVA_SCAN_SECRET")
    if len(scan_secret)<32: raise RuntimeError("NOVA_SCAN_SECRET must contain at least 32 characters.")
    worker_url=(os.getenv("NOVA_WORKER_URL") or DEFAULT_WORKER).rstrip("/")
    client=TelegramClient(StringSession(session_string),api_id,api_hash)
    async with httpx.AsyncClient(timeout=60.0) as http:
        groups=await get_pending(http,worker_url,scan_secret)
        if not groups:
            print("Nova scan queue: no pending groups.")
            return
        group=groups[0]
        chat_id=int(group["chat_id"])
        title=group.get("title") or str(chat_id)
        print(f"Scanning queued Nova group: {title} ({chat_id})")
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise RuntimeError("Stored Telegram session is no longer authorized. Re-export a fresh session locally.")
            dialogs={}
            async for dialog in client.iter_dialogs():
                try:
                    dialogs[group_chat_id(dialog.entity)]=dialog.entity
                except ValueError:
                    continue
            entity=dialogs.get(chat_id)
            if entity is None:
                error="Telethon account is not a member of this group or cannot access it."
                await report_result(http,worker_url,scan_secret,chat_id,False,error)
                raise RuntimeError(error)
            try:
                total=await scan_group(client,http,worker_url,scan_secret,entity,group)
            except FloodWaitError as exc:
                error=f"Telegram FloodWait: retry after {int(exc.seconds)} seconds."
                await report_result(http,worker_url,scan_secret,chat_id,False,error)
                raise RuntimeError(error) from exc
            except Exception as exc:
                await report_result(http,worker_url,scan_secret,chat_id,False,f"{type(exc).__name__}: {exc}")
                raise
            await report_result(http,worker_url,scan_secret,chat_id,True)
            print(f"Complete: {total} human members synced for {title}.")
        finally:
            await client.disconnect()

if __name__=="__main__":
    try: asyncio.run(run())
    except KeyboardInterrupt:
        print("Scan cancelled."); raise SystemExit(130)
    except Exception as exc:
        print(f"Nova MTProto scan failed: {type(exc).__name__}: {exc}",file=sys.stderr); raise SystemExit(1)
