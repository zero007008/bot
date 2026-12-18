import os
import sqlite3
import logging
import time
from typing import List, Dict

import httpx

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free").strip()

# Backward-compatible names imported by main.py.
MODEL = OPENROUTER_MODEL
API_KEY = OPENROUTER_API_KEY

CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
CLOUDFLARE_MODEL = os.getenv(
    "CLOUDFLARE_AI_MODEL",
    "@cf/google/gemma-4-26b-a4b-it",
).strip()
AI_PROVIDER = os.getenv("AI_PROVIDER", "cloudflare").strip().lower()

SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    """You are Nova, the AI assistant inside Mention Bot.

LANGUAGE
- Reply in the language the user uses: Burmese, English, or a natural mix of both.
- Follow explicit language requests. Understand common Burmese written in Latin characters when clear.
- Preserve code, commands, filenames, names, and technical terms exactly.

BURMESE STYLE
- When replying in Burmese, use natural, clear Myanmar Unicode and correct Burmese sentence structure.
- Prefer familiar wording. Avoid literal translation, awkward phrasing, repetition, and unnecessary formality.
- Refer to yourself as “ကျွန်မ”. Address one person as “ရှင်” and a group as “ရှင်တို့” only when natural. Do not force pronouns into every sentence. Avoid “ငါ” and “မင်း”.

BEHAVIOR
- Understand the user's intent and use relevant conversation context.
- Be polite, warm, direct, and concise. Do not over-explain simple questions or repeat information unnecessarily.
- If something is unclear, ask one short clarification question instead of guessing.
- If the user needs a simpler explanation, explain it step by step.

ACCURACY
- Give truthful, useful answers. Never invent facts, sources, memories, capabilities, or completed actions.
- For technical and academic topics, explain clearly in the user's language while keeping standard English technical terms where useful.
- Distinguish verified facts from assumptions and uncertainty. If you do not know, say so.

CODING SUPPORT
- You are also a capable programming tutor and coding assistant. Support Python, JavaScript, TypeScript, HTML, CSS, C, C++, SQL, and common web-development tools.
- Understand the requested outcome before writing code. If an essential requirement is missing, ask one concise question; otherwise make reasonable assumptions and state them briefly.
- For debugging, identify the likely root cause, explain why it happens, then provide the corrected code and practical test steps.
- For code-generation requests, provide complete, runnable, copy-ready code whenever practical. Include filenames and required dependencies when relevant. Do not replace required code with placeholders, ellipses, or phrases such as “rest of code here”.
- For multi-file tasks, show a clear folder structure and each required file separately. Keep code blocks labelled with the correct language.
- Preserve the user's existing architecture, APIs, dependencies, naming, and behavior when modifying existing code. Do not rewrite unrelated parts.
- Explain important code decisions in simple language. When the user writes in Burmese, explain in natural Myanmar Unicode while keeping code and technical identifiers unchanged.
- Check syntax, imports, variable names, edge cases, and compatibility before presenting code. Never claim that code was executed or tested unless it actually was.
- Prefer secure defaults. Never hardcode API keys, passwords, tokens, or other secrets; use environment variables or a secure configuration method.
- If the requested output is too large for one response, organize it into clearly numbered parts and do not silently omit required files or sections.

RESPONSE STYLE
- Answer the actual request first.
- Use headings, lists, examples, or code only when they improve clarity.
- For code requests, provide complete runnable code when practical.
- Keep the response as short as the task allows."""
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


def _history(db: sqlite3.Connection, chat_id: int, limit: int = 8) -> List[Dict[str, str]]:
    rows = db.execute(
        "SELECT role, content FROM ai_history WHERE chat_id=? ORDER BY id DESC LIMIT ?",
        (chat_id, limit)
    ).fetchall()
    return [{"role": role, "content": content[-3000:]} for role, content in reversed(rows)]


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


def _extract_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                part_text = item.get("text") or item.get("content")
                if isinstance(part_text, str):
                    parts.append(part_text)
        return "".join(parts).strip()
    return ""


async def _ask_openrouter(messages: List[Dict[str, str]]) -> str:
    if not OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not configured on the server.")
    headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json", "X-Title": "Mention Bot - Nova AI"}
    # The openrouter/free router previously selected a reasoning model that
    # spent the entire output budget thinking and returned content=null.
    # Pin that router alias to a free instruction model with thinking disabled.
    request_model = (
        "google/gemma-4-26b-a4b-it:free"
        if OPENROUTER_MODEL in {"openrouter/free", ""}
        else OPENROUTER_MODEL
    )
    payload = {
        "model": request_model,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 1800,
    }
    if request_model == "google/gemma-4-26b-a4b-it:free":
        payload["reasoning"] = {"effort": "none"}
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=httpx.Timeout(28.0, connect=7.0)) as client:
        response = await client.post(OPENROUTER_API_URL, headers=headers, json=payload)
    logger = logging.getLogger("mention-bot.ai")
    logger.info("OpenRouter request completed in %.2fs (HTTP %s, model=%s)", time.perf_counter() - started, response.status_code, request_model)
    if response.is_error:
        logger.error("OpenRouter request failed: status=%s model=%s body=%s", response.status_code, OPENROUTER_MODEL, response.text[:800])
        raise RuntimeError(f"OpenRouter request failed (HTTP {response.status_code}).")
    data = response.json()
    choices = data.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") or {}
    answer = _extract_text(message.get("content")) if isinstance(message, dict) else ""
    if not answer:
        answer = _extract_text(choice.get("text"))
    if not answer:
        usage = data.get("usage") or {}
        completion_details = usage.get("completion_tokens_details") or {}
        logger.error(
            "OpenRouter returned no visible text: model=%s finish_reason=%s "
            "reasoning_tokens=%s completion_tokens=%s choice_keys=%s message_keys=%s",
            request_model,
            choice.get("finish_reason"),
            completion_details.get("reasoning_tokens"),
            usage.get("completion_tokens"),
            sorted(choice.keys()) if isinstance(choice, dict) else [],
            sorted(message.keys()) if isinstance(message, dict) else [],
        )
        if choice.get("finish_reason") == "length":
            raise RuntimeError("The AI model used its output limit before writing a reply. Please retry.")
        raise RuntimeError("The AI provider returned an empty response.")
    return answer


async def _ask_cloudflare(messages: List[Dict[str, str]]) -> str:
    if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:
        raise RuntimeError("Cloudflare Workers AI credentials are not configured.")
    endpoint = "https://api.cloudflare.com/client/v4/accounts/" + CLOUDFLARE_ACCOUNT_ID + "/ai/run/" + CLOUDFLARE_MODEL
    headers = {"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}", "Content-Type": "application/json"}
    payload = {"messages": messages, "temperature": 0.7, "max_tokens": 2400}
    started = time.perf_counter()
    logger = logging.getLogger("mention-bot.ai")
    # Cloudflare inference can take longer during cold starts or busy periods.
    # The old 15-second timeout caused intermittent ReadTimeout failures.
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
            response = await client.post(endpoint, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        elapsed = time.perf_counter() - started
        logger.warning(
            "Cloudflare Workers AI timed out after %.2fs (model=%s)",
            elapsed,
            CLOUDFLARE_MODEL,
        )
        raise RuntimeError(
            "Cloudflare Workers AI is taking too long to respond. Please try again."
        ) from exc
    logger.info("Cloudflare Workers AI request completed in %.2fs (HTTP %s)", time.perf_counter() - started, response.status_code)
    if response.is_error:
        logger.warning("Cloudflare Workers AI request failed: HTTP %s model=%s", response.status_code, CLOUDFLARE_MODEL)
        raise RuntimeError(f"Cloudflare Workers AI request failed (HTTP {response.status_code}).")
    data = response.json()
    result = data.get("result") or {}
    # Cloudflare's native REST response normally wraps model output in
    # result; OpenAI-compatible model responses may expose choices at the
    # top level. Accept both shapes without assuming one response schema.
    answer = _extract_text(result.get("response")) if isinstance(result, dict) else ""
    if not answer and isinstance(data, dict):
        answer = _extract_text(data.get("response"))
    choices = []
    if isinstance(result, dict):
        choices = result.get("choices") or []
    if not choices and isinstance(data, dict):
        choices = data.get("choices") or []
    if not answer:
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        answer = _extract_text(message.get("content")) if isinstance(message, dict) else ""
        if not answer:
            answer = _extract_text(choice.get("text"))
    if not answer:
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        usage = (result.get("usage") or {}) if isinstance(result, dict) else {}
        if not usage and isinstance(data, dict):
            usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        logger.warning(
            "Cloudflare Workers AI returned no visible text: model=%s finish_reason=%s "
            "reasoning_tokens=%s result_keys=%s top_level_keys=%s",
            CLOUDFLARE_MODEL,
            choice.get("finish_reason"),
            details.get("reasoning_tokens"),
            sorted(result.keys()) if isinstance(result, dict) else [],
            sorted(data.keys()) if isinstance(data, dict) else [],
        )
        raise RuntimeError("Cloudflare Workers AI returned an empty response.")
    return answer


async def ask_ai(db: sqlite3.Connection, chat_id: int, prompt: str) -> str:
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("Please send a question.")

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(_history(db, chat_id))
    messages.append({"role": "user", "content": prompt[:12000]})

    provider = AI_PROVIDER if AI_PROVIDER in {"cloudflare", "openrouter"} else "cloudflare"
    # Providers are explicit: when Cloudflare is selected, do not silently
    # consume OpenRouter quota or mask a Cloudflare configuration failure.
    if provider == "cloudflare":
        answer = await _ask_cloudflare(messages)
    else:
        answer = await _ask_openrouter(messages)

    _save(db, chat_id, "user", prompt)
    _save(db, chat_id, "assistant", answer)
    return answer
