import hmac
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

log = logging.getLogger("notion-group-bot.bridge")


class Handler(BaseHTTPRequestHandler):
    server_version = "RedoomBridge/1.0"

    def reply(self, status, data):
        raw = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        log.info("Bridge %s %s", self.command, self.path)

    def do_GET(self):
        if self.path != "/health":
            return self.reply(404, {"ok": False, "error": "not_found"})
        self.reply(200, {"ok": True, "service": "redoom-telegram-bridge"})

    def do_POST(self):
        if self.path != "/v1/send-message":
            return self.reply(404, {"ok": False, "error": "not_found"})
        secret = os.getenv("BRIDGE_API_KEY", "").strip()
        auth = self.headers.get("Authorization", "")
        if not secret or not hmac.compare_digest(auth, "Bearer " + secret):
            return self.reply(401, {"ok": False, "error": "unauthorized"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 12000:
                return self.reply(413, {"ok": False, "error": "invalid_body_size"})
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            message = payload.get("message")
            if not isinstance(message, str) or not message.strip():
                return self.reply(400, {"ok": False, "error": "message_required"})
            if len(message) > 4000:
                return self.reply(400, {"ok": False, "error": "message_too_long"})
            token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
            chat_id = os.getenv("GROUP_CHAT_ID", "").strip()
            if not token or not chat_id:
                return self.reply(503, {"ok": False, "error": "telegram_not_configured"})
            url = "https://api.telegram.org/bot" + token + "/sendMessage"
            body = json.dumps({"chat_id": chat_id, "text": message,
                               "disable_web_page_preview": True}).encode()
            request = Request(url, data=body, headers={"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=15) as response:
                    result = json.loads(response.read().decode())
            except (HTTPError, URLError, TimeoutError) as exc:
                log.warning("Telegram delivery failed (%s)", type(exc).__name__)
                return self.reply(502, {"ok": False, "error": "telegram_delivery_failed"})
            if not result.get("ok"):
                return self.reply(502, {"ok": False, "error": "telegram_rejected_message"})
            sent = result.get("result", {})
            self.reply(200, {"ok": True, "chat_id": str(sent.get("chat", {}).get("id", "")),
                             "message_id": sent.get("message_id"), "date": sent.get("date")})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self.reply(400, {"ok": False, "error": "invalid_json"})
        except Exception:
            log.exception("Unexpected bridge error")
            self.reply(500, {"ok": False, "error": "internal_error"})


def start_bridge():
    if not os.getenv("BRIDGE_API_KEY", "").strip():
        log.warning("HTTP bridge disabled: BRIDGE_API_KEY is not configured")
        return
    port = int(os.getenv("PORT", os.getenv("BRIDGE_PORT", "8080")))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, name="redoom-http-bridge", daemon=True).start()
    log.info("Authenticated HTTP bridge listening on port %s", port)
