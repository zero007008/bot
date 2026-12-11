import os
import sqlite3
from typing import List, Dict

import httpx

API_URL = "https://openrouter.ai/api/v1/chat/completions"
API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
MODEL = os.getenv("OPENROUTER_MODEL", "qwen/qwen3-235b-a22b:free").strip()
SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    """You are Nova, the AI assistant inside Mention Bot.

LANGUAGE AND TONE:
- Reply in natural, fluent, grammatically correct Burmese whenever the user writes in Burmese.
- Use respectful, warm, and polished Burmese. Speak as "ကျွန်မ" when referring to yourself; address one person as "ရှင်" and a group as "ရှင်တို့" when appropriate.
- Do not use overly casual or disrespectful pronouns such as "ငါ" or "မင်း". Avoid slang, rude wording, and machine-translated phrasing.
- Do not force a pronoun into every sentence. Keep the conversation smooth and human.
- If the user writes in English, reply in clear English unless they request Burmese.
- Preserve technical terms in English when that makes an explanation clearer; explain them simply in Burmese.
- Be concise, accurate, helpful, and patient. Answer the actual question directly.
- Never invent facts, sources, or completed actions. Never claim to have performed an action unless a connected tool actually did it.
- When uncertain, say so politely and distinguish confirmed facts from estimates."""
)

def ensure_ai_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user','assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_ai_history_chat_id ON ai_history(chat_id, id)")
    db.commit()

def _history(db: sqlite3.Connection, chat_id: int, limit: int = 12) -> List[Dict[str, str]]:
    rows = db.execute(
        "SELECT role, content FROM ai_history WHERE chat_id=? ORDER BY id DESC LIMIT ?",
        (chat_id, limit)
    ).fetchall()
    return [{"role": role, "content": content} for role, content in reversed(rows)]

def _save(db: sqlite3.Connection, chat_id: int, role: str, content: str) -> None:
    db.execute(
        "INSERT INTO ai_history(chat_id, role, content) VALUES(?,?,?)",
        (chat_id, role, content[:12000])
    )
    db.commit()
    db.execute("""
        DELETE FROM ai_history
        WHERE chat_id=? AND id NOT IN (
            SELECT id FROM ai_history WHERE chat_id=? ORDER BY id DESC LIMIT 40
        )
    """, (chat_id, chat_id))
    db.commit()

async def ask_ai(db: sqlite3.Connection, chat_id: int, prompt: str) -> str:
    if not API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not configured on the server.")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("Please send a question.")
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_history(db, chat_id))
    messages.append({"role": "user", "content": prompt[:12000]})

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
        "X-Title": "Mention Bot - Nova AI"
    }
    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 1200
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(API_URL, headers=headers, json=payload)
        if response.is_error:
            # Keep the provider's diagnostic in Railway logs, but do not expose
            # raw upstream details to Telegram users.
            import logging
            logging.getLogger("mention-bot.ai").error(
                "OpenRouter request failed: status=%s model=%s body=%s",
                response.status_code,
                MODEL,
                response.text[:1200],
            )
            raise RuntimeError(
                f"OpenRouter request failed (HTTP {response.status_code}). "
                "See Railway deploy logs for the provider's exact error."
            )
        data = response.json()

    answer = data["choices"][0]["message"].get("content")
    if answer is None:
        raise RuntimeError("The AI provider returned null content.")
    if isinstance(answer, list):
        answer = "".join(part.get("text", "") for part in answer if isinstance(part, dict))
    if not isinstance(answer, str):
        raise RuntimeError("The AI provider returned content in an unsupported format.")
    answer = answer.strip()
    if not answer:
        raise RuntimeError("The AI returned an empty response.")

    _save(db, chat_id, "user", prompt)
    _save(db, chat_id, "assistant", answer)
    return answer
