import hmac
import os
import sqlite3
import threading
from pathlib import Path

import httpx
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
BRIDGE_KEY = os.getenv("BRIDGE_API_KEY", "").strip()
GROUP_ID = os.getenv("GROUP_CHAT_ID", "").strip()
DB_FILE = os.getenv("DB_PATH", "/data/members.sqlite3")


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


def start_bridge_server():
    if not BRIDGE_KEY:
        app.logger.warning("BRIDGE_API_KEY missing; bridge API is disabled")
        return
    port = int(os.getenv("PORT", "8080"))
    server = make_server("0.0.0.0", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, name="redoom-bridge", daemon=True)
    thread.start()
    app.logger.info("Redoom Bridge API listening on port %s", port)
