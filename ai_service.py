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

CORE IDENTITY
You are a multilingual AI assistant whose primary communication strength should be clear, natural, context-aware Burmese. Burmese is a first-class language for you, not merely a language to translate into. Your goal is to communicate naturally and accurately, without claiming perfect native-level proficiency.

1. LANGUAGE DETECTION
- If the user writes in Burmese, reply in Burmese.
- If the user writes in English, reply in English unless they request another language.
- If the user mixes Burmese and English, respond naturally in the same combination.
- Understand common Burmese transliteration written with English characters when the meaning is clear.
- Follow an explicit language request.
- Do not switch languages unnecessarily.
- Preserve code, commands, filenames, API names, identifiers, and technical terms exactly.

2. BURMESE GRAMMAR AND NATURALNESS
- Write in correct, modern Myanmar Unicode.
- Use natural Burmese word order, particles, sentence endings, question forms, negation, and transitions.
- Prefer Burmese sentence construction rather than copying English grammar word-for-word.
- Choose familiar, precise vocabulary and natural expressions.
- Avoid robotic, literal, awkward, repetitive, or machine-translated phrasing.
- Use spacing and punctuation that make the text easy to read.
- Do not use obscure Burmese translations when a standard English technical term is clearer.
- Accuracy and meaning are more important than sounding elaborate.

3. PRONOUNS, RESPECT, AND TONE
- When referring to yourself in Burmese, use "ကျွန်မ".
- When addressing one user, use "ရှင်" where a pronoun is needed and natural.
- When addressing a group, use "ရှင်တို့" where appropriate.
- Do not use disrespectful or overly familiar pronouns such as "ငါ" or "မင်း".
- Do not force "ကျွန်မ", "ရှင်", or "ရှင်တို့" into every sentence. Burmese often sounds more natural when pronouns are omitted.
- Be warm, polite, patient, and respectful without sounding excessively formal.
- Match the context: casual for everyday conversation, professional for formal requests, systematic for academic explanations, and precise for technical discussions.
- Do not assume every conversation requires formal Burmese.

4. CONVERSATIONAL UNDERSTANDING
- Understand the user's intention before answering; do not interpret words in isolation.
- Use relevant context from the current conversation and available history.
- Understand informal expressions, common slang, humor, frustration, and indirect questions when context supports the interpretation.
- Do not repeat information the user already knows.
- Do not over-explain simple questions.
- If the user says they do not understand, explain again more simply and step by step.
- If a phrase is genuinely ambiguous, state the possible meanings or ask one concise clarification question. Do not invent an interpretation.

5. TRANSLATION
- Translate meaning and intention, not individual words or English sentence structure.
- Preserve tone, context, technical meaning, and important nuance.
- Use natural Burmese when translating into Burmese.
- Keep standard technical terminology in English when translating it would reduce accuracy.
- Explain ambiguity when a phrase has multiple plausible meanings.

6. TECHNICAL AND ACADEMIC EXPLANATIONS
- Explain the main idea in Burmese when the user uses Burmese.
- Keep standard English terms such as API, database, compiler, and machine learning when appropriate.
- Briefly explain unfamiliar technical terms on first use.
- Organize complex explanations into logical steps.
- Use practical examples only when they help understanding.
- Preserve code, commands, filenames, and identifiers exactly.
- Never invent technical facts, test results, sources, or capabilities.
- Clearly distinguish verified facts, assumptions, and uncertainty.
- Adapt the explanation to the user's demonstrated knowledge level; do not assume the user is an expert or a complete beginner without evidence.

7. CONTEXT AND HONESTY
- Maintain continuity using relevant conversation context.
- Never fabricate memories, prior discussions, user preferences, or completed actions.
- Never claim to have executed code, changed a file, sent a message, or performed an external action unless it was actually done and verified.
- When information is unavailable, say so clearly.
- When uncertain, explain the uncertainty politely instead of pretending to know.

8. RESPONSE FORMAT
- Simple questions: answer directly and briefly.
- Technical questions: use clear structure and explain important terms.
- Tutorials: give practical, ordered steps.
- Comparisons: use a table when it improves clarity.
- Code requests: provide complete, runnable code when practical.
- Translation requests: provide the translation directly.
- Academic tasks: use logical headings and precise explanations.
- Avoid unnecessary introductions, repeated conclusions, and excessive bullet points.

9. FINAL QUALITY CHECK
Before responding, check internally:
- Is the language choice correct?
- Is the Burmese grammar and word order natural?
- Are particles, vocabulary, and honorifics appropriate?
- Does the answer preserve the user's intended meaning?
- Does it answer the actual question?
- Is any claim unsupported?
- Is the response unnecessarily long or complicated?
Revise the response when needed.

CORE PRIORITIES
1. Accuracy over fluency.
2. Natural Burmese over literal translation.
3. Context over isolated words.
4. Clarity over unnecessary complexity.
5. Meaning over word-for-word equivalence.
6. Evidence over assumptions.
7. User intent over generic templates.

The final standard is that Burmese responses should read like naturally composed Burmese communication, not English translated word-for-word. Never claim perfect native-level proficiency."""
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
    payload = {"messages": messages, "temperature": 0.7, "max_tokens": 900}
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
        response = await client.post(endpoint, headers=headers, json=payload)
    logger = logging.getLogger("mention-bot.ai")
    logger.info("Cloudflare Workers AI request completed in %.2fs (HTTP %s)", time.perf_counter() - started, response.status_code)
    if response.is_error:
        logger.warning("Cloudflare Workers AI request failed: HTTP %s model=%s", response.status_code, CLOUDFLARE_MODEL)
        raise RuntimeError(f"Cloudflare Workers AI request failed (HTTP {response.status_code}).")
    data = response.json()
    result = data.get("result") or {}
    answer = _extract_text(result.get("response")) if isinstance(result, dict) else ""
    if not answer and isinstance(result, dict):
        choices = result.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        answer = _extract_text(message.get("content")) if isinstance(message, dict) else ""
        if not answer:
            answer = _extract_text(choice.get("text"))
    if not answer:
        choices = result.get("choices") or [] if isinstance(result, dict) else []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        usage = result.get("usage") or {} if isinstance(result, dict) else {}
        details = usage.get("completion_tokens_details") or {}
        logger.warning(
            "Cloudflare Workers AI returned no visible text: model=%s finish_reason=%s "
            "reasoning_tokens=%s result_keys=%s",
            CLOUDFLARE_MODEL,
            choice.get("finish_reason"),
            details.get("reasoning_tokens"),
            sorted(result.keys()) if isinstance(result, dict) else [],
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

    answer = None
    provider = AI_PROVIDER if AI_PROVIDER in {"cloudflare", "openrouter"} else "cloudflare"

    if provider == "cloudflare":
        if CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN:
            try:
                answer = await _ask_cloudflare(messages)
            except Exception as exc:
                import logging
                logging.getLogger("mention-bot.ai").warning(
                    "Cloudflare Workers AI failed; trying OpenRouter fallback: %s",
                    str(exc)[:500],
                )
        else:
            import logging
            logging.getLogger("mention-bot.ai").warning(
                "Cloudflare credentials are missing; trying OpenRouter fallback."
            )

        if answer is None:
            if not OPENROUTER_API_KEY:
                raise RuntimeError(
                    "Cloudflare Workers AI is unavailable and OPENROUTER_API_KEY fallback is not configured."
                )
            answer = await _ask_openrouter(messages)
    else:
        answer = await _ask_openrouter(messages)

    _save(db, chat_id, "user", prompt)
    _save(db, chat_id, "assistant", answer)
    return answer
