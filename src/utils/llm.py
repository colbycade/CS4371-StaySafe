"""Main LLM (openai/gpt-oss-120b on Groq): one request per call, temperature 0, responses cached on disk."""

import datetime as dt
import hashlib
import json
import time

from groq import Groq, GroqError

from src.config import CACHE_DIR, GROQ_API_KEY, GROQ_MODEL
from src.utils.validation import unsupported_numbers

LLM_CACHE = CACHE_DIR / "groq"
LLM_CACHE.mkdir(parents=True, exist_ok=True)

_client = Groq(api_key=GROQ_API_KEY, timeout=60) if GROQ_API_KEY else None
_last_call = 0.0


class LLMError(RuntimeError):
    """The LLM could not be reached or returned an unusable response."""


def chat(system: str, user: str, json_mode: bool = False,
         max_completion_tokens: int | None = None,
         reasoning_effort: str | None = None) -> str:
    """Reply text for one system + user message. Identical requests are answered from the cache."""
    global _last_call
    body = {
        "model": GROQ_MODEL,
        "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if max_completion_tokens is not None:
        body["max_completion_tokens"] = max_completion_tokens
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    path = LLM_CACHE / f"{hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()}.json"
    if path.exists():
        return json.loads(path.read_text())["content"]
    if _client is None:
        raise LLMError("GROQ_API_KEY is not set")

    wait = 1.0 - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    try:
        response = _client.chat.completions.create(**body)
        content = response.choices[0].message.content
    except (GroqError, IndexError) as e:
        raise LLMError(f"Groq request failed: {e}") from e
    finally:
        _last_call = time.monotonic()

    retrieved_at = dt.datetime.now(dt.timezone.utc).isoformat()
    path.write_text(json.dumps({"request": body, "response": response.to_dict(), "retrieved_at": retrieved_at,
                                "content": content}, indent=2))
    return content


def grounded_chat(system: str, data: str, attempts: int = 2) -> str | None:
    """Reply to `data` whose every number appears in `data`, or None if all `attempts` fail the number check."""
    prompt = data
    for _ in range(attempts):
        text = chat(system, prompt)
        bad = unsupported_numbers(text, data)
        if not bad:
            return text
        prompt = (f"{data}\n\nYour previous answer used numbers that are not in the data ({', '.join(bad)}). "
                  "Rewrite it using only numbers from the data.")
    return None
