import hashlib
import hmac
import json
import os
import sqlite3
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

from flask import Blueprint, jsonify, request, send_file

team_bp = Blueprint("team_management", __name__)
DB_FILE = os.getenv("DB_PATH", "/persistent/members.sqlite3")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OWNER_ID_RAW = os.getenv("NOVA_OWNER_ID", "").strip()
OWNER_ID = int(OWNER_ID_RAW) if OWNER_ID_RAW.isdigit() else None
ALLOWED_ROLES = {"Admin", "Channel Manager", "Group Manager", "Moderator"}
MAX_INIT_AGE = 3600


def connect_db():
    Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def ensure_team_schema(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS team_roles (
      user_id INTEGER PRIMARY KEY,
      display_name TEXT NOT NULL DEFAULT '',
      username TEXT NOT NULL DEFAULT '',
      role TEXT NOT NULL CHECK(role IN ('Admin','Channel Manager','Group Manager','Moderator')),
      granted_by INTEGER NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_tasks (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      title TEXT NOT NULL,
      description TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','In Progress','Completed')),
      assigned_to INTEGER,
      created_by INTEGER NOT NULL,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_announcements (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      title TEXT NOT NULL,
      body TEXT NOT NULL,
      created_by INTEGER NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_audit_logs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      actor_id INTEGER NOT NULL,
      action TEXT NOT NULL,
      target TEXT NOT NULL DEFAULT '',
      details TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS bot_groups (
      chat_id INTEGER PRIMARY KEY,
      title TEXT NOT NULL DEFAULT '',
      type TEXT NOT NULL DEFAULT 'supergroup',
      username TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'active',
      added_at TEXT NOT NULL,
      last_seen TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS group_mention_activity (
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
    );
    CREATE INDEX IF NOT EXISTS idx_group_mentions_chat_day ON group_mention_activity(chat_id,day);
    CREATE INDEX IF NOT EXISTS idx_team_tasks_status ON team_tasks(status);
    CREATE INDEX IF NOT EXISTS idx_team_audit_created ON team_audit_logs(created_at);
    """)
    conn.commit()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def validate_init_data(raw):
    if not BOT_TOKEN or not raw:
        return None, "Telegram Mini App authentication is not configured."
    try:
        pairs = dict(parse_qsl(raw, keep_blank_values=True, strict_parsing=True))
        supplied_hash = pairs.pop("hash", "")
        if not supplied_hash:
            return None, "Missing Telegram signature."
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, supplied_hash):
            return None, "Invalid Telegram signature."
        auth_date = int(pairs.get("auth_date", "0"))
        age = int(time.time()) - auth_date
        if age < -60 or age > MAX_INIT_AGE:
            return None, "Telegram session expired. Reopen the Mini App from Nova."
        user = json.loads(pairs.get("user", "{}"))
        uid = int(user.get("id", 0))
        if uid <= 0:
            return None, "Telegram user identity is missing."
        return {"id": uid, "name": " ".join(x for x in [user.get("first_name"), user.get("last_name")] if x) or str(uid),
                "username": user.get("username", "")}, None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None, "Invalid Telegram session data."


def require_user():
    raw = request.headers.get("X-Telegram-Init-Data", "")
    user, error = validate_init_data(raw)
    if error:
        return None, (jsonify({"ok": False, "error": error}), 401)
    if OWNER_ID is None:
        return None, (jsonify({"ok": False, "error": "Set NOVA_OWNER_ID in Railway Variables before using Team Management."}), 503)
    return user, None


def current_role(conn, uid):
    if uid == OWNER_ID:
        return "Owner"
    row = conn.execute("SELECT role FROM team_roles WHERE user_id=?", (uid,)).fetchone()
    return row["role"] if row else "Member"


def audit(conn, actor, action, target="", details=""):
    conn.execute("INSERT INTO team_audit_logs(actor_id,action,target,details,created_at) VALUES(?,?,?,?,?)",
                 (actor, action, str(target), str(details)[:1000], now_iso()))
    conn.commit()


def authorized(roles):
    user, failure = require_user()
    if failure:
        return None, None, failure
    conn = connect_db()
    ensure_team_schema(conn)
    role = current_role(conn, user["id"])
    if role not in roles:
        conn.close()
        return None, None, (jsonify({"ok": False, "error": "You do not have permission for this action."}), 403)
    return user, conn, None


@team_bp.get("/team")
def team_page():
    return send_file(Path(__file__).with_name("team_dashboard.html"))


@team_bp.get("/team/api/bootstrap")
def bootstrap():
    user, conn, failure = authorized({"Owner", "Admin", "Channel Manager", "Group Manager", "Moderator"})
    if failure:
        return failure
    try:
        groups = [dict(r) for r in conn.execute(
            "SELECT chat_id,title,type,username,status,added_at,last_seen FROM bot_groups ORDER BY status DESC,title COLLATE NOCASE"
        )]
        active_ids = [int(g["chat_id"]) for g in groups if g["status"] == "active"]
        requested = (request.args.get("group_id") or "all").strip()
        if requested == "all":
            scope_ids = active_ids
            selected_group = "all"
        else:
            try:
                selected_id = int(requested)
            except ValueError:
                return jsonify({"ok": False, "error": "Invalid group selection."}), 400
            if selected_id not in active_ids:
                return jsonify({"ok": False, "error": "This group is not currently active for Nova."}), 404
            scope_ids = [selected_id]
            selected_group = selected_id

        member_total = active_total = activity_total = 0
        mention_total = mention_received_total = 0
        recent_members = []
        recent_mentions = []
        if scope_ids:
            marks = ",".join("?" for _ in scope_ids)
            cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            member_total = conn.execute(
                f"SELECT COUNT(DISTINCT uid) FROM members WHERE chat IN ({marks})", scope_ids
            ).fetchone()[0]
            # Active means the user actually sent a message in the last 30 days;
            # a Telethon member scan must not mark every scanned member as active.
            active_total = conn.execute(
                f"SELECT COUNT(DISTINCT uid) FROM activity_counts WHERE chat IN ({marks}) AND day>=date('now','-30 days')",
                scope_ids
            ).fetchone()[0]
            recent_members = [dict(r) for r in conn.execute(
                f"""SELECT m.uid AS user_id,m.name,m.seen,m.chat AS chat_id,
                    COALESCE(g.title,CAST(m.chat AS TEXT)) AS group_title
                    FROM members m LEFT JOIN bot_groups g ON g.chat_id=m.chat
                    WHERE m.chat IN ({marks}) ORDER BY m.seen DESC LIMIT 50""", scope_ids
            )]
            activity_total = conn.execute(
                f"SELECT COALESCE(SUM(message_count),0) FROM activity_counts WHERE chat IN ({marks}) AND day>=date('now','-7 days')",
                scope_ids
            ).fetchone()[0]
            mention_total = conn.execute(
                f"SELECT COUNT(*) FROM group_mention_activity WHERE chat_id IN ({marks}) AND day>=date('now','-7 days')",
                scope_ids
            ).fetchone()[0]
            mention_received_total = conn.execute(
                f"SELECT COUNT(*) FROM group_mention_activity WHERE chat_id IN ({marks}) AND target_uid IS NOT NULL AND day>=date('now','-7 days')",
                scope_ids
            ).fetchone()[0]
            recent_mentions = [dict(r) for r in conn.execute(
                f"""SELECT a.sender_uid,a.sender_name,a.target_uid,a.target_name,a.target_username,
                    a.mention_type,a.created_at,a.chat_id,
                    COALESCE(g.title,CAST(a.chat_id AS TEXT)) AS group_title
                    FROM group_mention_activity a LEFT JOIN bot_groups g ON g.chat_id=a.chat_id
                    WHERE a.chat_id IN ({marks}) AND a.day>=date('now','-7 days')
                    ORDER BY a.created_at DESC LIMIT 20""", scope_ids
            )]
        for group in groups:
            gid = int(group["chat_id"])
            group["members_count"] = conn.execute("SELECT COUNT(*) FROM members WHERE chat=?", (gid,)).fetchone()[0]
            group["messages_week"] = conn.execute(
                "SELECT COALESCE(SUM(message_count),0) FROM activity_counts WHERE chat=? AND day>=date('now','-7 days')", (gid,)
            ).fetchone()[0]
            group["mentions_week"] = conn.execute(
                "SELECT COUNT(*) FROM group_mention_activity WHERE chat_id=? AND day>=date('now','-7 days')", (gid,)
            ).fetchone()[0]

        tasks = [dict(r) for r in conn.execute("SELECT * FROM team_tasks ORDER BY id DESC LIMIT 8")]
        task_counts = {r["status"]: r["n"] for r in conn.execute("SELECT status,COUNT(*) n FROM team_tasks GROUP BY status")}
        roles = [{"user_id": OWNER_ID, "display_name": "Project Owner", "username": "", "role": "Owner", "created_at": "Protected"}] + [
            dict(r) for r in conn.execute("SELECT user_id,display_name,username,role,created_at FROM team_roles ORDER BY created_at DESC")
        ]
        announcements = [dict(r) for r in conn.execute("SELECT * FROM team_announcements ORDER BY id DESC LIMIT 5")]
        logs = [dict(r) for r in conn.execute("SELECT * FROM team_audit_logs ORDER BY id DESC LIMIT 8")]
        return jsonify({
            "ok": True, "user": user, "role": current_role(conn, user["id"]),
            "groups": groups, "selected_group": selected_group,
            "stats": {
                "groups": len(active_ids), "members": member_total, "active": active_total,
                "messages_week": activity_total, "mentions_week": mention_total,
                "mentions_received_week": mention_received_total,
                "tasks_pending": task_counts.get("Pending", 0),
                "tasks_progress": task_counts.get("In Progress", 0),
                "tasks_done": task_counts.get("Completed", 0),
                "announcements": conn.execute("SELECT COUNT(*) FROM team_announcements").fetchone()[0]
            },
            "members": recent_members, "mentions": recent_mentions,
            "roles": roles, "tasks": tasks,
            "announcements": announcements, "logs": logs
        })
    finally:
        conn.close()


@team_bp.get("/team/api/members")
def list_members():
    user, conn, failure = authorized({"Owner", "Admin", "Channel Manager", "Group Manager", "Moderator"})
    if failure:
        return failure
    try:
        groups = [int(r["chat_id"]) for r in conn.execute(
            "SELECT chat_id FROM bot_groups WHERE status='active'"
        )]
        requested = (request.args.get("group_id") or "all").strip()
        if requested == "all":
            scope_ids = groups
        else:
            try:
                selected = int(requested)
            except ValueError:
                return jsonify({"ok": False, "error": "Invalid group selection."}), 400
            if selected not in groups:
                return jsonify({"ok": False, "error": "This group is not currently active for Nova."}), 404
            scope_ids = [selected]
        try:
            limit = max(1, min(100, int(request.args.get("limit", 100))))
            offset = max(0, int(request.args.get("offset", 0)))
        except ValueError:
            return jsonify({"ok": False, "error": "Invalid pagination values."}), 400
        search = (request.args.get("q") or "").strip()[:100]
        if not scope_ids:
            return jsonify({"ok": True, "members": [], "total": 0, "limit": limit, "offset": offset, "query": search})
        marks = ",".join("?" for _ in scope_ids)
        where = f"m.chat IN ({marks})"
        params = list(scope_ids)
        if search:
            where += " AND (m.name LIKE ? OR CAST(m.uid AS TEXT) LIKE ?)"
            pattern = f"%{search}%"
            params.extend([pattern, pattern])
        total = conn.execute(
            f"SELECT COUNT(*) FROM members m WHERE {where}", params
        ).fetchone()[0]
        rows = [dict(r) for r in conn.execute(
            f"""SELECT m.uid AS user_id,m.name,m.seen,m.chat AS chat_id,
                COALESCE(g.title,CAST(m.chat AS TEXT)) AS group_title
                FROM members m LEFT JOIN bot_groups g ON g.chat_id=m.chat
                WHERE {where} ORDER BY m.seen DESC LIMIT ? OFFSET ?""",
            [*params, limit, offset]
        )]
        return jsonify({"ok": True, "members": rows, "total": total, "limit": limit, "offset": offset, "query": search})
    finally:
        conn.close()


@team_bp.post("/team/api/roles")
def set_role():
    user, conn, failure = authorized({"Owner"})
    if failure:
        return failure
    try:
        body = request.get_json(silent=True) or {}
        try:
            target_id = int(body.get("user_id", 0))
        except (ValueError, TypeError):
            target_id = 0
        role = str(body.get("role", "")).strip()
        name = str(body.get("display_name", "")).strip()[:120]
        username = str(body.get("username", "")).strip().lstrip("@")[:64]
        if target_id <= 0 or role not in ALLOWED_ROLES:
            return jsonify({"ok": False, "error": "Enter a valid Telegram numeric ID and an allowed role."}), 400
        if target_id == OWNER_ID:
            return jsonify({"ok": False, "error": "Owner role is protected and cannot be changed."}), 403
        conn.execute("""INSERT INTO team_roles(user_id,display_name,username,role,granted_by,created_at)
          VALUES(?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,
          username=excluded.username,role=excluded.role,granted_by=excluded.granted_by,created_at=excluded.created_at""",
          (target_id, name or str(target_id), username, role, user["id"], now_iso()))
        audit(conn, user["id"], "role_granted", target_id, role)
        return jsonify({"ok": True})
    finally:
        conn.close()


@team_bp.delete("/team/api/roles/<int:target_id>")
def remove_role(target_id):
    user, conn, failure = authorized({"Owner"})
    if failure:
        return failure
    try:
        if target_id == OWNER_ID:
            return jsonify({"ok": False, "error": "Owner access cannot be removed."}), 403
        conn.execute("DELETE FROM team_roles WHERE user_id=?", (target_id,))
        audit(conn, user["id"], "role_revoked", target_id, "Role reset to Member")
        return jsonify({"ok": True})
    finally:
        conn.close()


@team_bp.post("/team/api/tasks")
def create_task():
    user, conn, failure = authorized({"Owner", "Admin", "Group Manager"})
    if failure:
        return failure
    try:
        body = request.get_json(silent=True) or {}
        title = str(body.get("title", "")).strip()[:160]
        description = str(body.get("description", "")).strip()[:2000]
        if not title:
            return jsonify({"ok": False, "error": "Task title is required."}), 400
        stamp = now_iso()
        cur = conn.execute("INSERT INTO team_tasks(title,description,created_by,created_at,updated_at) VALUES(?,?,?,?,?)",
                           (title, description, user["id"], stamp, stamp))
        audit(conn, user["id"], "task_created", cur.lastrowid, title)
        return jsonify({"ok": True, "id": cur.lastrowid})
    finally:
        conn.close()


@team_bp.post("/team/api/announcements")
def create_announcement():
    user, conn, failure = authorized({"Owner", "Admin", "Channel Manager"})
    if failure:
        return failure
    try:
        body = request.get_json(silent=True) or {}
        title = str(body.get("title", "")).strip()[:160]
        body_text = str(body.get("body", "")).strip()[:4000]
        if not title or not body_text:
            return jsonify({"ok": False, "error": "Announcement title and message are required."}), 400
        cur = conn.execute("INSERT INTO team_announcements(title,body,created_by,created_at) VALUES(?,?,?,?)",
                           (title, body_text, user["id"], now_iso()))
        audit(conn, user["id"], "announcement_created", cur.lastrowid, title)
        return jsonify({"ok": True, "id": cur.lastrowid})
    finally:
        conn.close()


@team_bp.patch("/team/api/tasks/<int:task_id>")
def update_task(task_id):
    user, conn, failure = authorized({"Owner", "Admin", "Group Manager"})
    if failure:
        return failure
    try:
        body = request.get_json(silent=True) or {}
        status = str(body.get("status", ""))
        if status not in {"Pending", "In Progress", "Completed"}:
            return jsonify({"ok": False, "error": "Invalid task status."}), 400
        conn.execute("UPDATE team_tasks SET status=?,updated_at=? WHERE id=?", (status, now_iso(), task_id))
        audit(conn, user["id"], "task_updated", task_id, status)
        return jsonify({"ok": True})
    finally:
        conn.close()
