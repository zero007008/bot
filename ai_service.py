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

    choices = data.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") or {}
    answer = message.get("content") if isinstance(message, dict) else None
    if answer is None:
        # Log response metadata only: never log the user's prompt, API key,
        # hidden reasoning, or full provider response.
        import logging
        logging.getLogger("mention-bot.ai").error(
            "OpenRouter returned null content: model=%s response_model=%s "
            "request_id=%s finish_reason=%s choice_keys=%s message_keys=%s "
            "has_refusal=%s has_reasoning=%s usage=%s",
            MODEL,
            data.get("model"),
            response.headers.get("x-request-id"),
            choice.get("finish_reason"),
            sorted(choice.keys()) if isinstance(choice, dict) else [],
            sorted(message.keys()) if isinstance(message, dict) else [],
            bool(message.get("refusal")) if isinstance(message, dict) else False,
            bool(message.get("reasoning") or message.get("reasoning_details")) if isinstance(message, dict) else False,
            data.get("usage"),
        )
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
