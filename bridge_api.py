import hmac
import html
import os
import sqlite3
import threading
from pathlib import Path

import httpx
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

app = Flask(__name__)
from team_management import team_bp
app.register_blueprint(team_bp)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
BRIDGE_KEY = os.getenv("BRIDGE_API_KEY", "").strip()
GROUP_ID = os.getenv("GROUP_CHAT_ID", "").strip()
DB_FILE = os.getenv("DB_PATH", "/persistent/members.sqlite3")


def target_chat():
    if GROUP_ID:
        try:
            return int(GROUP_ID)
        except ValueError:
            return None
    if not Path(DB_FILE).exists():
        return None
    try:
        with sqlite3.connect(DB_FILE) as db:
            try:
                row = db.execute("SELECT value FROM bot_settings WHERE key='group_chat_id'").fetchone()
                if row:
                    return int(row[0])
            except sqlite3.Error:
                pass
            row = db.execute("SELECT chat FROM members ORDER BY seen DESC LIMIT 1").fetchone()
        return int(row[0]) if row else None
    except sqlite3.Error:
        return None


def authorized():
    supplied = request.headers.get("X-Bridge-Key", "")
    return bool(BRIDGE_KEY and supplied and hmac.compare_digest(supplied, BRIDGE_KEY))


def telegram_call(method, *, data=None, files=None):
    if not TOKEN:
        raise RuntimeError("Telegram bot token is not configured")
    response = httpx.post(
        f"https://api.telegram.org/bot{TOKEN}/{method}",
        data=data,
        files=files,
        timeout=90.0,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", "Telegram API error"))
    return payload["result"]


@app.get("/bridge/health")
def health():
    return jsonify({"ok": True, "service": "Redoom Bridge"})


@app.post("/bridge/send")
def send_to_group():
    if not authorized():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    chat_id = target_chat()
    if not chat_id:
        return jsonify({
            "ok": False,
            "error": "Group not identified. Set GROUP_CHAT_ID or let the bot observe a group message first."
        }), 400

    text = (request.form.get("text") or "").strip()
    photo = request.files.get("photo")
    document = request.files.get("document")
    photo_url = (request.form.get("photo_url") or "").strip()
    document_url = (request.form.get("document_url") or "").strip()

    try:
        if photo:
            result = telegram_call(
                "sendPhoto",
                data={"chat_id": chat_id, "caption": text[:1024]},
                files={"photo": (photo.filename or "image.jpg", photo.stream, photo.mimetype or "application/octet-stream")},
            )
            return jsonify({"ok": True, "type": "photo", "message_id": result["message_id"]})
        if document:
            result = telegram_call(
                "sendDocument",
                data={"chat_id": chat_id, "caption": text[:1024]},
                files={"document": (document.filename or "file", document.stream, document.mimetype or "application/octet-stream")},
            )
            return jsonify({"ok": True, "type": "document", "message_id": result["message_id"]})
        if photo_url:
            result = telegram_call("sendPhoto", data={"chat_id": chat_id, "photo": photo_url, "caption": text[:1024]})
            return jsonify({"ok": True, "type": "photo_url", "message_id": result["message_id"]})
        if document_url:
            result = telegram_call("sendDocument", data={"chat_id": chat_id, "document": document_url, "caption": text[:1024]})
            return jsonify({"ok": True, "type": "document_url", "message_id": result["message_id"]})
        if not text:
            return jsonify({"ok": False, "error": "Provide text, photo, or document."}), 400
        result = telegram_call("sendMessage", data={"chat_id": chat_id, "text": text[:4096]})
        return jsonify({"ok": True, "type": "text", "message_id": result["message_id"]})
    except Exception:
        app.logger.exception("Bridge send failed")
        return jsonify({"ok": False, "error": "Telegram send failed. Check bot permissions and media format."}), 502


@app.get("/members")
def members_dashboard():
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mention Bot · Members</title><style>
:root{color-scheme:light;--pink:#ec4899;--deep:#be185d;--soft:#fce7f3;--ink:#31243a;--muted:#8b7b91}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(145deg,#fff7fb,#f5f0ff);font:15px system-ui,-apple-system,sans-serif;color:var(--ink);min-height:100vh}
main{max-width:900px;margin:auto;padding:28px 18px}.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
h1{font-size:25px;margin:0}.sub{color:var(--muted);margin:6px 0 22px}.pill{background:#fff;border:1px solid #f5c5df;border-radius:99px;padding:8px 12px;color:var(--deep)}
.panel,.stat{background:#fff;border:1px solid #f5d7e8;border-radius:20px;padding:18px;box-shadow:0 12px 35px #a855f71a}
.auth{display:flex;gap:9px;flex-wrap:wrap}.auth input{flex:1;min-width:190px;padding:13px;border:1px solid #ead5e6;border-radius:12px;font:inherit}
button{border:0;border-radius:13px;padding:12px 16px;font:600 14px system-ui;cursor:pointer;background:var(--pink);color:white;box-shadow:0 7px 16px #ec489933}
button.secondary{background:var(--soft);color:var(--deep);box-shadow:none}.actions{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}
.stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:14px 0}.num{font-size:29px;font-weight:750;color:var(--deep)}
.list{margin-top:14px}.member{display:flex;justify-content:space-between;gap:12px;padding:12px 2px;border-bottom:1px solid #f5e8f0}.member:last-child{border:0}.name{font-weight:650}.meta{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
#notice{color:var(--deep);min-height:22px;font-size:13px}@media(max-width:500px){main{padding:20px 13px}.stats{grid-template-columns:1fr 1fr}.panel{padding:14px}}
</style></head><body><main>
<div class="top"><div><h1>🌸 Mention Bot</h1><div class="sub">Members Dashboard</div></div><span class="pill">Notion-connected directory</span></div>
<section class="panel"><div class="auth"><input id="key" type="password" placeholder="Bridge API key" autocomplete="current-password"><button id="connect">Connect</button></div><div id="notice">Enter your Bridge API key to load the group directory.</div></section>
<div class="stats"><section class="stat"><div class="meta">TOTAL MEMBERS</div><div class="num" id="total">—</div></section><section class="stat"><div class="meta">ACTIVE MEMBERS</div><div class="num" id="active">—</div></section></div>
<div class="actions"><button id="refresh">↻ Refresh Members</button><button id="mention">♡ Mention All</button></div>
<section class="panel list"><div class="top"><strong>Member List</strong><span class="meta" id="group"></span></div><div id="members" class="meta" style="margin-top:12px">Connect to view members.</div></section>
</main><script>
const key=document.getElementById('key'),notice=document.getElementById('notice');
key.value=sessionStorage.getItem('mention_bridge_key')||'';
function auth(){return {'X-Bridge-Key':key.value}}
async function load(){if(!key.value){notice.textContent='Enter your Bridge API key first.';return}
notice.textContent='Loading members…';try{const r=await fetch('/bridge/members',{headers:auth()});const d=await r.json();if(!r.ok)throw Error(d.error||'Could not load members');sessionStorage.setItem('mention_bridge_key',key.value);
document.getElementById('total').textContent=d.total;document.getElementById('active').textContent=d.active;document.getElementById('group').textContent='Group '+d.group_id;
const box=document.getElementById('members');box.replaceChildren();if(!d.members.length){box.textContent='No members yet. Run /all in your Telegram group to collect the member list.'}
for(const m of d.members){const row=document.createElement('div');row.className='member';const left=document.createElement('div');const n=document.createElement('div');n.className='name';n.textContent=m.name;const meta=document.createElement('div');meta.className='meta';meta.textContent=(m.username?'@'+m.username+' · ':'')+'ID '+m.id;left.append(n,meta);const status=document.createElement('span');status.className='pill';status.textContent='Active';row.append(left,status);box.append(row)}notice.textContent='Connected · directory loaded.'}catch(e){notice.textContent=e.message}}
async function mention(){if(!key.value){notice.textContent='Enter your Bridge API key first.';return}if(!confirm('Mention all saved members in the connected Telegram group?'))return;notice.textContent='Sending mentions…';try{const r=await fetch('/bridge/mention',{method:'POST',headers:auth()});const d=await r.json();if(!r.ok)throw Error(d.error||'Mention failed');notice.textContent='Mention sent to '+d.members+' members.'}catch(e){notice.textContent=e.message}}
document.getElementById('connect').onclick=load;document.getElementById('refresh').onclick=load;document.getElementById('mention').onclick=mention;
if(key.value)load();
</script></body></html>"""


@app.get("/bridge/members")
def list_members():
    if not authorized():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    chat_id = target_chat()
    if not chat_id:
        return jsonify({"ok": False, "error": "Group not configured. Run /setgroup in the Telegram group."}), 400
    try:
        with sqlite3.connect(DB_FILE) as db:
            rows = db.execute(
                "SELECT uid,name,seen FROM members WHERE chat=? ORDER BY name COLLATE NOCASE",
                (chat_id,),
            ).fetchall()
        members = []
        for uid, name, seen in rows:
            display = name or str(uid)
            username = display[1:] if display.startswith("@") else ""
            members.append({"id": int(uid), "name": display, "username": username, "seen": seen})
        return jsonify({"ok": True, "group_id": chat_id, "total": len(members),
                        "active": len(members), "members": members})
    except sqlite3.Error:
        app.logger.exception("Member list query failed")
        return jsonify({"ok": False, "error": "Member database is unavailable."}), 500


@app.post("/bridge/mention")
def mention_members():
    if not authorized():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    chat_id = target_chat()
    if not chat_id:
        return jsonify({"ok": False, "error": "Group not configured."}), 400
    try:
        with sqlite3.connect(DB_FILE) as db:
            rows = db.execute(
                "SELECT uid,name FROM members WHERE chat=? ORDER BY seen DESC",
                (chat_id,),
            ).fetchall()
        if not rows:
            return jsonify({"ok": False, "error": "No saved members. Run /all in Telegram first."}), 400
        chunks, current = [], "Attention everyone!\n\n"
        for uid, name in rows:
            mention = '<a href="tg://user?id=' + str(int(uid)) + '">' + html.escape(name or str(uid)) + '</a> '
            if len(current) + len(mention) > 3800:
                chunks.append(current)
                current = ""
            current += mention
        if current.strip():
            chunks.append(current)
        for chunk in chunks:
            telegram_call("sendMessage", data={"chat_id": chat_id, "text": chunk, "parse_mode": "HTML"})
        return jsonify({"ok": True, "members": len(rows), "messages": len(chunks)})
    except Exception:
        app.logger.exception("Dashboard mention failed")
        return jsonify({"ok": False, "error": "Telegram could not send the mentions."}), 502


@app.post("/bridge/mtproto-session")
def import_mtproto_session():
    """Accept an owner-authenticated Telethon StringSession for persistent MTProto login."""
    if not authorized():
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    session_value = (request.form.get("session") or "").strip()
    if not session_value or len(session_value) > 4096 or any(ch.isspace() for ch in session_value):
        return jsonify({"ok": False, "error": "Invalid Telethon session payload."}), 400

    session_path = Path(os.getenv("TG_SESSION_PATH", "/persistent/telegram_user") + ".sessionstring")
    temp_path = session_path.with_suffix(session_path.suffix + ".tmp")
    try:
        session_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(session_value, encoding="utf-8")
        os.replace(temp_path, session_path)
        return jsonify({"ok": True, "message": "Session imported. Restart the bot service to activate it."})
    except OSError:
        app.logger.exception("MTProto session import failed")
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return jsonify({"ok": False, "error": "Could not save the session to persistent storage."}), 500


def start_bridge_server():
    if not BRIDGE_KEY and not os.getenv("NOVA_OWNER_ID", "").strip():
        app.logger.warning("Bridge API and Nova Team Mini App are disabled: configure BRIDGE_API_KEY or NOVA_OWNER_ID")
        return
    port = int(os.getenv("PORT", "8080"))
    server = make_server("0.0.0.0", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, name="redoom-bridge", daemon=True)
    thread.start()
    app.logger.info("Redoom Bridge API listening on port %s", port)
