"""Task 3: compare LLM neighbourhood estimates with Task 1 reported-incident averages."""

import datetime as dt
import hashlib
import json
import math
import os
import time

import pandas as pd
import requests

from src.config import CACHE_DIR, CITY, GROQ_MODEL, INCIDENT_TABLE, OLLAMA_BASE_URL, OUTPUT_DIR
from src.utils.llm import LLMError, chat

OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:1b")
OLLAMA_CACHE = CACHE_DIR / "ollama"
OLLAMA_CACHE.mkdir(parents=True, exist_ok=True)
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_CACHE = CACHE_DIR / "openrouter"
OPENROUTER_CACHE.mkdir(parents=True, exist_ok=True)
MAX_COMPLETION_TOKENS = 8192
SYSTEM = """Return one JSON object with exactly one key, \"neighbourhoods\".
Its value must be a list of objects with exactly these fields:
  \"name\": a neighbourhood name from the user message,
  \"rating\": an integer from 1 (fewest reported incidents) to 5 (most),
  \"estimated_incidents_per_month\": a non-negative number.
Include each neighbourhood once. Do not add explanations or Markdown. Treat estimates as your own estimates.
"""
_last_ollama_call = 0.0
_last_openrouter_call = 0.0


def real_levels() -> pd.DataFrame:
    """Return each Task 1 neighbourhood's mean incidents per neighbourhood-month."""
    if not INCIDENT_TABLE.exists():
        raise FileNotFoundError(
            f"{INCIDENT_TABLE} is missing. Run python -m src.task1_incidents first."
        )
    monthly = pd.read_parquet(INCIDENT_TABLE, columns=["neighbourhood", "incidents"])
    if monthly.empty or monthly["neighbourhood"].isna().any():
        raise ValueError(f"{INCIDENT_TABLE} has no usable neighbourhood incident rows.")
    levels = (monthly.groupby("neighbourhood", as_index=False)["incidents"].mean()
              .rename(columns={"incidents": "avg_monthly_incidents"}))
    if levels["neighbourhood"].duplicated().any() or not levels["avg_monthly_incidents"].map(math.isfinite).all():
        raise ValueError("Task 1 neighbourhood averages are invalid.")
    return levels.sort_values("neighbourhood", key=lambda s: s.str.casefold(), ignore_index=True)


def request_text(levels: pd.DataFrame, with_data: bool) -> str:
    """Build the user message; the no-data run includes names only."""
    names = levels["neighbourhood"].tolist()
    text = (f"Estimate reported incidents in {CITY}. Rate each neighbourhood from 1 to 5 and estimate its "
            "average number of reported incidents per month. Return the required JSON.\n\n"
            "Neighbourhoods:\n" + "\n".join(names))
    if with_data:
        rows = levels.assign(avg_monthly_incidents=levels["avg_monthly_incidents"].round(1))
        text += ("\n\nHere are the Task 1 average reported incidents per neighbourhood-month. Use these figures "
                 "to rate and estimate each neighbourhood.\n" +
                 rows.to_csv(index=False, columns=["neighbourhood", "avg_monthly_incidents"]))
    return text


def ollama_chat(user: str) -> str:
    """Call the local Ollama OpenAI-compatible endpoint, caching each response on disk."""
    global _last_ollama_call
    base = OLLAMA_BASE_URL.rstrip("/")
    endpoint = base + "/chat/completions" if base.endswith("/v1") else base + "/v1/chat/completions"
    body = {"model": OLLAMA_MODEL, "temperature": 0,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}}
    key = hashlib.sha256(json.dumps({"url": endpoint, "body": body}, sort_keys=True).encode()).hexdigest()
    path = OLLAMA_CACHE / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["content"]

    wait = 1.0 - (time.monotonic() - _last_ollama_call)
    if wait > 0:
        time.sleep(wait)
    try:
        response = requests.post(endpoint, json=body, timeout=600)
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
    except (requests.RequestException, KeyError, IndexError, ValueError) as e:
        raise LLMError(f"Ollama request failed. Check that Ollama is running and {OLLAMA_MODEL} is available: {e}") from e
    finally:
        _last_ollama_call = time.monotonic()

    path.write_text(json.dumps({"request": body, "response": payload,
                                "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                                "content": content}, indent=2), encoding="utf-8")
    return content


def openrouter_chat(user: str) -> str:
    """Use the free OpenRouter model as the required fallback when Groq is unavailable."""
    global _last_openrouter_call
    body = {"model": OPENROUTER_MODEL, "temperature": 0,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}}
    key = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    path = OPENROUTER_CACHE / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["content"]
    if not OPENROUTER_API_KEY:
        raise LLMError("OPENROUTER_API_KEY is not set")

    wait = 1.0 - (time.monotonic() - _last_openrouter_call)
    if wait > 0:
        time.sleep(wait)
    try:
        response = requests.post(OPENROUTER_URL, headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"},
                                 json=body, timeout=180)
        response.raise_for_status()
        payload = response.json()
        content = payload["choices"][0]["message"]["content"]
    except (requests.RequestException, KeyError, IndexError, ValueError) as e:
        raise LLMError(f"OpenRouter request failed: {e}") from e
    finally:
        _last_openrouter_call = time.monotonic()

    path.write_text(json.dumps({"request": body, "response": payload,
                                "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                                "content": content}, indent=2), encoding="utf-8")
    return content


def main_chat(user: str) -> tuple[str, str]:
    """Try required Groq first, then use OpenRouter's free router if Groq is unavailable."""
    try:
        return GROQ_MODEL, chat(SYSTEM, user, json_mode=True,
                                max_completion_tokens=MAX_COMPLETION_TOKENS,
                                reasoning_effort="low")
    except LLMError as groq_error:
        # Some Groq JSON-mode responses fail provider-side validation; retry the same JSON prompt
        # without response_format, then rely on parse_answer() for strict validation.
        if "json_validate_failed" in str(groq_error):
            try:
                return GROQ_MODEL, chat(SYSTEM, user, max_completion_tokens=MAX_COMPLETION_TOKENS,
                                        reasoning_effort="low")
            except LLMError as retry_error:
                groq_error = LLMError(f"Groq JSON-mode retry failed: {retry_error}")
        try:
            return f"OpenRouter/{OPENROUTER_MODEL}", openrouter_chat(user)
        except LLMError as fallback_error:
            raise LLMError(
                f"Groq was unavailable ({groq_error}); OpenRouter fallback failed ({fallback_error})."
            ) from groq_error


def parse_answer(raw: str) -> list[dict]:
    """Validate the required JSON fields and retain unknown names for the invented-name metric."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Model did not return valid JSON: {e}") from e
    if not isinstance(data, dict) or set(data) != {"neighbourhoods"} or not isinstance(data["neighbourhoods"], list):
        raise ValueError("JSON must contain only a 'neighbourhoods' list.")
    predictions = []
    seen = set()
    for row in data["neighbourhoods"]:
        if not isinstance(row, dict) or set(row) != {"name", "rating", "estimated_incidents_per_month"}:
            raise ValueError("Each neighbourhood must have name, rating, and estimated_incidents_per_month fields.")
        name, rating, estimate = row["name"], row["rating"], row["estimated_incidents_per_month"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each neighbourhood name must be non-empty text.")
        if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
            raise ValueError(f"Rating for {name!r} must be an integer from 1 to 5.")
        if (isinstance(estimate, bool) or not isinstance(estimate, (int, float))
                or not math.isfinite(estimate) or estimate < 0):
            raise ValueError(f"Incident estimate for {name!r} must be a finite, non-negative number.")
        key = name.strip().casefold()
        if key in seen:
            raise ValueError(f"Duplicate neighbourhood in response: {name}.")
        seen.add(key)
        predictions.append({"name": name.strip(), "rating": rating,
                            "estimated_incidents_per_month": float(estimate)})
    return predictions


def correction_request(user: str, error: ValueError) -> str:
    """Ask a provider to correct one invalid response while preserving the original input."""
    return (f"{user}\n\nYour previous JSON response failed validation: {error}. Return the complete corrected JSON. "
            "Every rating must be an unquoted JSON integer from 1 to 5. Every estimate must be a JSON number "
            "that is zero or greater. Include each listed neighbourhood once and use exactly the required fields.")


def compare(levels: pd.DataFrame, predictions: list[dict]) -> dict:
    """Compute Task 3's rank correlation, real top-five overlap, error, skipped, and invented names."""
    real = {row.neighbourhood.casefold(): row for row in levels.itertuples(index=False)}
    by_name = {row["name"].casefold(): row for row in predictions}
    matched = [(real[name], prediction) for name, prediction in by_name.items() if name in real]
    if matched:
        real_ranks = pd.Series([pair[0].avg_monthly_incidents for pair in matched])
        model_ranks = pd.Series([pair[1]["rating"] for pair in matched])
        # Spearman is Pearson correlation over ranks; ranking first avoids pandas' optional SciPy dependency.
        correlation = real_ranks.rank().corr(model_ranks.rank())
        errors = [abs(p["estimated_incidents_per_month"] - r.avg_monthly_incidents) /
                  r.avg_monthly_incidents * 100 for r, p in matched if r.avg_monthly_incidents > 0]
        median_error = float(pd.Series(errors).median()) if errors else float("nan")
    else:
        correlation, median_error = float("nan"), float("nan")

    real_top = set(levels.sort_values(["avg_monthly_incidents", "neighbourhood"],
                                      ascending=[False, True]).head(5)["neighbourhood"].str.casefold())
    ranked_predictions = sorted((p for p in predictions if p["name"].casefold() in real),
                                key=lambda p: (-p["rating"], -p["estimated_incidents_per_month"], p["name"].casefold()))
    model_top = {p["name"].casefold() for p in ranked_predictions[:5]}
    return {
        "spearman_rank_correlation": None if pd.isna(correlation) else float(correlation),
        "real_top5_in_model_top5": len(real_top & model_top),
        "median_percentage_error": None if pd.isna(median_error) else median_error,
        "skipped_neighbourhoods": sorted((set(real) - set(by_name)), key=str.casefold),
        "invented_neighbourhoods": sorted((set(by_name) - set(real)), key=str.casefold),
    }


def main() -> None:
    levels = real_levels()
    answers, comparisons = [], []
    for condition, with_data in (("without_data", False), ("with_data", True)):
        user = request_text(levels, with_data)
        model_name, raw = main_chat(user)
        retry_prompt = None
        try:
            predictions = parse_answer(raw)
        except ValueError as error:
            retry_prompt = correction_request(user, error)
            model_name, raw = main_chat(retry_prompt)
            predictions = parse_answer(raw)
        metrics = compare(levels, predictions)
        answer = {"model": model_name, "condition": condition, "system_prompt": SYSTEM, "request": user,
                  "raw_response": raw, "validated_predictions": predictions}
        if retry_prompt:
            answer["validation_retry_request"] = retry_prompt
        answers.append(answer)
        comparisons.append({"model": model_name, "condition": condition, **metrics})
    for condition, with_data in (("without_data", False), ("with_data", True)):
        user = request_text(levels, with_data)
        raw = ollama_chat(user)
        retry_prompt = None
        try:
            predictions = parse_answer(raw)
        except ValueError as error:
            retry_prompt = correction_request(user, error)
            raw = ollama_chat(retry_prompt)
            predictions = parse_answer(raw)
        metrics = compare(levels, predictions)
        answer = {"model": f"Ollama/{OLLAMA_MODEL}", "condition": condition,
                  "system_prompt": SYSTEM, "request": user,
                  "raw_response": raw, "validated_predictions": predictions}
        if retry_prompt:
            answer["validation_retry_request"] = retry_prompt
        answers.append(answer)
        comparisons.append({"model": f"Ollama/{OLLAMA_MODEL}", "condition": condition, **metrics})

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUTPUT_DIR / "t3_llm_answers.json").write_text(
        json.dumps(answers, indent=2, ensure_ascii=False), encoding="utf-8")
    pd.DataFrame(comparisons).to_csv(OUTPUT_DIR / "t3_comparison.csv", index=False)
    lines = [f"Task 3: {CITY} neighbourhood incident estimates", "",
             "Real figures are the Task 1 mean incidents per neighbourhood-month. Spearman correlation compares "
             "LLM ratings with those averages; top-five overlap counts real top-five neighbourhoods also ranked "
             "in the model's top five. Percentage error is the median absolute error divided by the real average.", ""]
    for row in comparisons:
        lines.extend([f"{row['model']} ({row['condition']}):",
                      f"  Spearman rank correlation: {row['spearman_rank_correlation']}",
                      f"  Real top-five neighbourhoods also in model top five: {row['real_top5_in_model_top5']} of 5",
                      f"  Median percentage error: {row['median_percentage_error']}",
                      f"  Skipped neighbourhoods: {', '.join(row['skipped_neighbourhoods']) or 'none'}",
                      f"  Invented neighbourhoods: {', '.join(row['invented_neighbourhoods']) or 'none'}", ""])
    lines.extend(["Conclusion: Do not rely on an LLM alone for neighbourhood incident levels. Its estimates come "
                  "from model memory and may be incomplete or inaccurate; use the Task 1 reported-incident data "
                  "for factual levels, and use the LLM only to explain supplied figures."])
    (OUTPUT_DIR / "t3_metrics.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Wrote t3_llm_answers.json, t3_comparison.csv, and t3_metrics.txt")


if __name__ == "__main__":
    main()
