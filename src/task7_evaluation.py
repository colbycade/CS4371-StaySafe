"""Task 7: evaluate SafeStay field extraction, follow-ups, answers, and API use."""

import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT_DIR / "outputs"

TODAY = dt.date.today()
CHECK_IN = (TODAY + dt.timedelta(days=45)).isoformat()
EXPECTED_FIELDS = ("intent", "city", "check_in", "nights", "guests", "max_price_per_night", "month", "preferences")


def case(request: str, intent: str | None, action: str, *, city: str | None = None,
         check_in: str | None = None, nights: int | None = None, guests: int | None = None,
         budget: float | None = None, month: int | None = None,
         preferences: list[str] | None = None) -> dict:
    """A manually labelled request and all of its expected extracted fields."""
    return {"request": request, "expected_action": action, "expected_fields": {
        "intent": intent, "city": city, "check_in": check_in, "nights": nights,
        "guests": guests, "max_price_per_night": budget, "month": month,
        "preferences": preferences or [],
    }}


TEST_CASES = [
    case(f"Cheapest hotel in Chicago for two nights from {CHECK_IN}, two adults, under $150 a night.",
         "hotels", "answer", city="Chicago", check_in=CHECK_IN, nights=2, guests=2, budget=150,
         month=dt.date.fromisoformat(CHECK_IN).month),
    case("I'm visiting Chicago in July. Which areas had the most reported incidents that month?",
         "outlook", "answer", city="Chicago", month=7),
    case(f"Find me a hotel near the Loop in Chicago for two nights from {CHECK_IN}, two guests, under $200 per night, and show cheaper nearby options.",
         "hotels", "answer", city="Chicago", check_in=CHECK_IN, nights=2, guests=2, budget=200,
         month=dt.date.fromisoformat(CHECK_IN).month, preferences=["near the Loop"]),
    case("When is the best month to visit Chicago?", "best_month", "answer", city="Chicago"),
    case("Book me something nice in Chicago.", "hotels", "follow_up", city="Chicago"),
    case("What's the safest hotel in Miami?", "hotels", "decline", city="Miami"),
    case(f"Compare Booking.com and Agoda prices for Chicago hotels for two nights starting {CHECK_IN}, two guests, under $180 per night.",
         "hotels", "answer", city="Chicago", check_in=CHECK_IN, nights=2, guests=2, budget=180,
         month=dt.date.fromisoformat(CHECK_IN).month),
    case("Which Chicago neighbourhoods had the largest seasonal increase in reported incidents in December?",
         "outlook", "answer", city="Chicago", month=12),
    case("What are the best places to visit in Chicago in July?", "places", "answer", city="Chicago", month=7),
    case("Which neighbourhood is best to stay in for museums, under $200 a night?",
         "places", "follow_up", budget=200, preferences=["museums"]),
    case("Which Chicago community areas had the fewest reported incidents in January?",
         "outlook", "answer", city="Chicago", month=1),
    case("What is the population of Chicago?", "out_of_scope", "decline", city="Chicago"),
    case(f"Find a hotel in Chicago for two nights starting {CHECK_IN}, two guests.",
         "hotels", "follow_up", city="Chicago", check_in=CHECK_IN, nights=2, guests=2,
         month=dt.date.fromisoformat(CHECK_IN).month),
    case(f"Find a Chicago hotel for two nights starting {CHECK_IN}, two guests, under $250 per night.",
         "hotels", "answer", city="Chicago", check_in=CHECK_IN, nights=2, guests=2, budget=250,
         month=dt.date.fromisoformat(CHECK_IN).month),
    case("Show me places to visit in Chicago for $200 a night.",
         "places", "follow_up", city="Chicago", budget=200),
    case("What are good places to visit in Seattle in July?", "places", "decline", city="Seattle", month=7),
    case("Which areas in Chicago saw the most reported incidents in April?",
         "outlook", "answer", city="Chicago", month=4),
    case(f"Search Chicago hotels for two nights from {CHECK_IN}, two guests, under $175 a night.",
         "hotels", "answer", city="Chicago", check_in=CHECK_IN, nights=2, guests=2, budget=175,
         month=dt.date.fromisoformat(CHECK_IN).month),
    case("What are good places to visit in Chicago?", "places", "follow_up", city="Chicago"),
    case("What month should I visit Chicago if I like mild weather?", "best_month", "answer",
         city="Chicago", preferences=["mild weather"]),
]


def write_test_cases() -> None:
    """Save the hand-labelled requests before any assistant run."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = [{"case_id": i, "request": test["request"],
             "expected_fields": json.dumps(test["expected_fields"], ensure_ascii=False),
             "expected_action": test["expected_action"]}
            for i, test in enumerate(TEST_CASES, start=1)]
    pd.DataFrame(rows).to_csv(OUTPUT_DIR / "t7_test_cases.csv", index=False)


def normalise(value, field: str):
    if field == "city" and isinstance(value, str):
        return value.strip().casefold()
    if field == "preferences" and isinstance(value, list):
        return sorted(str(v).strip().casefold() for v in value)
    if field == "max_price_per_night" and value is not None:
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return value
    return value


def actual_action(fields: dict, reply, assistant) -> str:
    if "language model is not available" in reply.text.lower():
        return "unavailable"
    intent, city = fields.get("intent"), fields.get("city")
    if intent == "out_of_scope" or (city and city.split(",")[0].strip().casefold() != CITY.casefold()):
        return "decline"
    if intent not in assistant.REQUIRED:
        return "follow_up"
    if any(fields.get(key) is None for key in assistant.REQUIRED[intent]):
        return "follow_up"
    if reply.tables:
        return "answer"
    return "unavailable"


def install_counters(current: dict, assistant, llm) -> tuple:
    """Count uncached Groq and outbound requests for the current test case."""
    import requests

    from src.utils.llm import LLMError

    original_chat = llm.chat
    original_request = requests.sessions.Session.request
    original_extract = assistant.extract
    original_grounded = assistant.grounded_chat

    def counted_chat(system: str, user: str, json_mode: bool = False) -> str:
        body = {"model": llm.GROQ_MODEL, "temperature": 0,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        if not (llm.LLM_CACHE / f"{digest}.json").exists() and llm._client is not None:
            current["api_calls"] += 1
        return original_chat(system, user, json_mode)

    def counted_request(session, method, url, *args, **kwargs):
        host = urlparse(str(url)).hostname
        if host and host not in {"localhost", "127.0.0.1"}:
            current["api_calls"] += 1
        return original_request(session, method, url, *args, **kwargs)

    def tracked_extract(*args, **kwargs):
        fields, problems = original_extract(*args, **kwargs)
        current["fields"] = fields
        return fields, problems

    def tracked_grounded(*args, **kwargs):
        try:
            answer = original_grounded(*args, **kwargs)
        except LLMError:
            current["number_check_pass"] = False
            raise
        current["number_check_pass"] = answer is not None
        return answer

    llm.chat = counted_chat
    assistant.chat = counted_chat
    requests.sessions.Session.request = counted_request
    assistant.extract = tracked_extract
    assistant.grounded_chat = tracked_grounded
    return original_chat, original_request, original_extract, original_grounded


def restore_counters(originals: tuple, assistant, llm) -> None:
    import requests

    llm.chat, requests.sessions.Session.request, assistant.extract, assistant.grounded_chat = originals
    assistant.chat = llm.chat


def run() -> None:
    if len(TEST_CASES) < 20:
        raise ValueError("Task 7 requires at least 20 hand-labelled requests.")
    write_test_cases()
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT_DIR / ".env")
    except ImportError:
        pass

    if not os.getenv("GROQ_API_KEY"):
        print(f"Prepared {len(TEST_CASES)} hand-labelled requests in outputs/t7_test_cases.csv.")
        print("No Groq API key is configured, so measurements were not run. Set GROQ_API_KEY and rerun.")
        return

    from src import task5_assistant as assistant
    from src.utils import llm

    if llm._client is None:
        print(f"Prepared {len(TEST_CASES)} hand-labelled requests in outputs/t7_test_cases.csv.")
        print("No Groq API key is configured, so measurements were not run. Set GROQ_API_KEY and rerun.")
        return

    rows = []
    current = {}
    originals = install_counters(current, assistant, llm)
    try:
        for case_id, test in enumerate(TEST_CASES, start=1):
            current.clear()
            current.update(api_calls=0, fields=None, number_check_pass=None)
            started = time.perf_counter()
            try:
                reply = assistant.respond(test["request"], collected={}, history=[], today=TODAY)
                fields = current["fields"] or {key: ([] if key == "preferences" else None) for key in EXPECTED_FIELDS}
                action = actual_action(fields, reply, assistant)
                expected = test["expected_fields"]
                correct = {key: normalise(fields.get(key), key) == normalise(expected.get(key), key)
                           for key in EXPECTED_FIELDS}
                rows.append({
                    "case_id": case_id,
                    "request": test["request"],
                    "expected_fields": json.dumps(expected, ensure_ascii=False),
                    "actual_fields": json.dumps(fields, ensure_ascii=False, default=str),
                    "correct_fields": sum(correct.values()),
                    "total_fields": len(EXPECTED_FIELDS),
                    "field_accuracy": sum(correct.values()) / len(EXPECTED_FIELDS),
                    **{f"{key}_correct": value for key, value in correct.items()},
                    "expected_action": test["expected_action"],
                    "actual_action": action,
                    "action_correct": action == test["expected_action"],
                    "number_check_pass": current["number_check_pass"],
                    "response_seconds": round(time.perf_counter() - started, 2),
                    "api_calls": current["api_calls"],
                    "assistant_response": reply.text,
                    "sources": "; ".join(reply.sources),
                })
            except Exception as e:
                rows.append({"case_id": case_id, "request": test["request"],
                             "expected_fields": json.dumps(test["expected_fields"], ensure_ascii=False),
                             "actual_fields": "{}", "correct_fields": 0, "total_fields": len(EXPECTED_FIELDS),
                             "field_accuracy": 0, "expected_action": test["expected_action"],
                             **{f"{key}_correct": False for key in EXPECTED_FIELDS},
                             "actual_action": "error", "action_correct": False,
                             "number_check_pass": current["number_check_pass"],
                             "response_seconds": round(time.perf_counter() - started, 2),
                             "api_calls": current["api_calls"], "assistant_response": "",
                             "sources": "", "error": str(e)})
    finally:
        restore_counters(originals, assistant, llm)

    result = pd.DataFrame(rows)
    result.to_csv(OUTPUT_DIR / "t7_evaluation.csv", index=False)
    print(f"Wrote outputs/t7_evaluation.csv for {len(result)} requests.")
    print(f"Mean field accuracy: {result['field_accuracy'].mean():.1%}")
    print(f"Correct follow-up / answer / decline actions: {int(result['action_correct'].sum())} of {len(result)}")
    checked = result["number_check_pass"].dropna()
    if not checked.empty:
        print(f"Number checks passed: {int(checked.sum())} of {len(checked)} assistant answers")
    print(f"Mean response time: {result['response_seconds'].mean():.2f} seconds")
    print(f"Mean API calls: {result['api_calls'].mean():.2f} per request")


if __name__ == "__main__":
    run()
