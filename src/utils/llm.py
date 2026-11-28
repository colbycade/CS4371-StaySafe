"""Main LLM (openai/gpt-oss-120b on Groq): one request per call, temperature 0, responses cached on disk."""

import datetime as dt
import hashlib
import json
import time

from groq import Groq, GroqError

from src.config import CACHE_DIR, GROQ_API_KEY, GROQ_MODEL

LLM_CACHE = CACHE_DIR / "groq"
LLM_CACHE.mkdir(parents=True, exist_ok=True)

_client = Groq(api_key=GROQ_API_KEY, timeout=60) if GROQ_API_KEY else None
_last_call = 0.0


class LLMError(RuntimeError):
    """The LLM could not be reached or returned an unusable response."""


def chat(system: str, user: str, json_mode: bool = False) -> str:
    """Reply text for one system + user message. Identical requests are answered from the cache."""
    global _last_call
    body = {
        "model": GROQ_MODEL,
        "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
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
