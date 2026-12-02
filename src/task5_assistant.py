"""Task 5: plain-English assistant that ties Tasks 2, 4, 6 and 8 together. The web app is app.py.

Per user message:
  1. Extract: the main LLM turns the message, plus the details collected so far, into JSON fields.
  2. Validate: the JSON is checked in code; invalid values are dropped (and asked for again if required).
  3. Scope: other cities and topics are declined; missing required fields become a follow-up question.
  4. Run: the matching Task 2/4/6/8 function runs.
  5. Answer: only those results go to the main LLM; its answer is shown only if it passes the number check,
     otherwise the tables are shown alone.

Task function interfaces used by the assistant and web app. Until a required function exists, the assistant says
that part is not available yet.
  task2_outlook.get_lists(month: int) -> DataFrame
      the 15 rows (5 most incidents, 5 largest seasonal increase, 5 fewest) with the persons/property split.
  task4_hotels.search(check_in: date, nights: int, guests: int, max_price: float) -> DataFrame
      hotels within budget, cheapest first; marks the cheapest overall and the cheapest outside Task 2's
      top-five most-reported neighbourhoods for the check-in month (`is_cheapest_in_budget`,
      `is_cheapest_outside_top5`, `in_top5_incident_areas`). Includes price per site, hotel_key,
      price_source, retrieved_at and nullable price_warning for each hotel's rates response.
  task4_hotels.get_hotel_inventory(check_in: date, nights: int, guests: int) -> DataFrame
      the complete hotel inventory for those stay details, before budget filtering; includes hotel_key,
      coordinates, neighbourhood, all site_prices, cheapest_site, nightly cheapest_price, stay_total,
      price_source, retrieved_at and nullable price_warning. Hotels with no returned rates remain in the inventory.
  task4_hotels.find_nearby_hotels(hotels: DataFrame, selected_hotel_key: str) -> DataFrame
      requires the complete get_hotel_inventory result; returns every other hotel with a price within 2 km,
      with the original columns plus distance_km, cheapest first.
  task4_hotels.load_hotels(month: int) -> DataFrame
      every Task 4 hotel priced for the next occurrence of that month, using a 3-night, 2-guest reference stay;
      includes name, lat, lon, neighbourhood, cheapest_price, price_source, retrieved_at and nullable price_warning.
  task6_best_months.best_months() -> DataFrame
      one row per month, ranked by the Task 6 score; the web app uses the columns month (1-12), avg_temp_f,
      avg_incidents, score (higher is better) and rank (1 = best).
  task8_attractions.recommend(month: int, max_price: float | None) -> (DataFrame, DataFrame)
      top 10 attractions (with name, lat, lon) and top 5 neighbourhoods; any hotel prices shown include
      their source and retrieval time.
  task8_attractions.summarise(month: int, attractions: DataFrame, neighbourhoods: DataFrame) -> str | None
      the number-checked summary of recommend's two tables, or None if it failed the check (web app).
"""

import calendar
import datetime as dt
import importlib
import json
from dataclasses import dataclass, field

import pandas as pd

from src.config import CITY, END_YEAR, GROQ_MODEL, OUTPUT_DIR, ROOT_DIR, START_YEAR
from src.utils.llm import LLMError, chat, grounded_chat

FIELDS = ("city", "check_in", "nights", "guests", "max_price_per_night", "month", "preferences")
INTENTS = {
    "outlook": "show which areas had more or fewer reported incidents in a month",
    "hotels": "search hotels",
    "best_month": "find the best month to visit",
    "places": "recommend places to visit and neighbourhoods",
}
REQUIRED = {
    "outlook": ("month",),
    "hotels": ("check_in", "nights", "guests", "max_price_per_night"),
    "best_month": (),
    "places": ("month",),
}
ASK_FOR = {
    "month": "which month you are interested in",
    "check_in": "your check-in date",
    "nights": "how many nights you are staying",
    "guests": "how many guests",
    "max_price_per_night": "your maximum price per night in US dollars",
}
MAX_DAYS_AHEAD = 330  # hotel prices only exist for dates that can still be booked (about 11 months)
HISTORY_TURNS = 6
INCIDENT_SOURCE = f"Chicago Data Portal crime reports {START_YEAR}-{END_YEAR} (Task 1 table)"
LLM_DOWN = "Sorry, the language model is not available right now"
NO_SUMMARY = "The summary could not be written because the language model did not respond"
# Groq's free tier allows 8,000 tokens a minute, so the answer step gets readable() tables without the
# per-row retrieval times (the tables under each answer show them).
NOT_FOR_ANSWER = ["retrieved_at", "price_age"]
OSM_SOURCE = "Attractions: © OpenStreetMap contributors (Overpass API)"

CAPABILITIES = (
    f"I can help you plan a stay in {CITY}: which areas had more or fewer reported incidents in a month, "
    "hotel prices within your budget, the best month to visit, and places to visit."
)

EXTRACT_SYSTEM = f"""You turn a traveler's message into JSON for SafeStay, a trip planner that covers {CITY} only.
Return one JSON object with exactly these keys:
  "intent": "outlook", "hotels", "best_month", "places", "out_of_scope", or null if unclear
  "city": the city the traveler names, or null
  "check_in": check-in date as YYYY-MM-DD, or null
  "nights": integer, or null
  "guests": integer, or null
  "max_price_per_night": number in US dollars, or null
  "month": month number 1-12 the traveler asks about, or null
  "preferences": list of short strings such as "museums" or "near the Loop", or []
Intents:
  outlook = which neighbourhoods had more or fewer reported incidents in a month
  hotels = finding or comparing hotel prices; a request to "book" is a hotel search
  best_month = when to visit
  places = places to visit, or neighbourhoods to stay in or explore
  out_of_scope = anything else
Rules:
- Fill a field only if the traveler states it or clearly implies it; otherwise use null. Never guess.
- Resolve relative dates ("next weekend", "12 March") against today's date, to the next future date.
- You get the details collected so far. Return them updated with the new message, keeping every value the
  new message does not change."""

ANSWER_SYSTEM = f"""You are SafeStay, a trip-planning assistant for {CITY}. Answer the traveler's request using only
the request details and the result tables (CSV) in the user message.
Rules:
- Every number you write must appear in that data; you may round it. Do not calculate new numbers (no sums,
  differences or percentages) and do not number list items.
- State only facts the data shows: name each place with the neighbourhood its row gives.
- Say "reported incidents". Never call a place safe, unsafe or dangerous, and never mention demographics.
- SafeStay only searches and compares prices; do not offer to book or take payment.
- At most 150 words: plain text or a short bulleted list."""


class TaskUnavailable(RuntimeError):
    """The Task 2/4/6/8 function the request needs is not implemented yet."""


@dataclass
class ToolResult:
    tables: dict[str, pd.DataFrame]
    sources: list[str]
    answer_notes: str = ""  # column meanings and what to point out, sent to the answer step with the tables


@dataclass
class Reply:
    text: str
    fields: dict  # details collected so far, carried into the next message
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)


def task_function(module: str, name: str):
    """`src.<module>.<name>`, or TaskUnavailable if the team has not written it yet."""
    fn = getattr(importlib.import_module(f"src.{module}"), name, None)
    if fn is None:
        raise TaskUnavailable(f"Sorry, this part of SafeStay is not available yet ({module}.{name} is not implemented).")
    return fn


def price_age(source: str, retrieved_at: str, now: dt.datetime | None = None) -> str:
    """Format one hotel's source and retrieval timestamp with its current age."""
    retrieved = dt.datetime.fromisoformat(retrieved_at)
    if retrieved.tzinfo is None:
        raise ValueError("retrieved_at must include a time zone")
    retrieved = retrieved.astimezone(dt.timezone.utc)
    minutes = max(0, int(((now or dt.datetime.now(dt.timezone.utc)) - retrieved).total_seconds() // 60))
    age = f"{minutes} min" if minutes < 60 else f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // 1440} days"
    return f"{source}, retrieved {retrieved:%Y-%m-%d %H:%M} UTC ({age} ago)"


def add_price_age_column(table: pd.DataFrame, now: dt.datetime | None = None) -> pd.DataFrame:
    """Return a copy with a human-readable price age for each hotel's rate response."""
    result = table.copy()
    result["price_age"] = [
        price_age(source, retrieved_at, now)
        for source, retrieved_at in zip(result["price_source"], result["retrieved_at"])
    ]
    return result


def readable(table: pd.DataFrame) -> pd.DataFrame:
    """`table` without keys, coordinates and empty columns; each hotel's prices by site become one text cell."""
    result = table.drop(columns=["hotel_key", "lat", "lon"], errors="ignore").dropna(axis=1, how="all")
    if "site_prices" in result:
        result["site_prices"] = ["; ".join(f"{p['site_name']} ${p['nightly_price']:g}" for p in prices)
                                 for prices in result["site_prices"]]
    return result


def stale_price_note(*tables: pd.DataFrame) -> str:
    """A notice when hotel prices in `tables` are cached ones because Xotelo did not answer, else ""."""
    stale = sum(int(t["price_warning"].notna().sum()) for t in tables if "price_warning" in t)
    return (f"The hotel price service (Xotelo) did not answer, so {stale} of the hotel prices shown are cached; "
            "the table shows when each was retrieved.") if stale else ""


# ---- 1-2. Extraction and validation ----

def _whole(value) -> int | None:
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _month(value) -> int | None:
    if isinstance(value, str):
        names = {n.lower(): i for i in range(1, 13) for n in (calendar.month_name[i], calendar.month_abbr[i])}
        if value.strip().lower() in names:
            return names[value.strip().lower()]
    return _whole(value)


def validate(raw: object, today: dt.date) -> tuple[dict, list[str]]:
    """Checked fields (None where missing or invalid) and a note for each value that was given but invalid."""
    fields = {"intent": None, **dict.fromkeys(FIELDS), "preferences": []}
    if not isinstance(raw, dict):
        return fields, []
    problems = []

    if raw.get("intent") in (*INTENTS, "out_of_scope"):
        fields["intent"] = raw["intent"]
    if isinstance(raw.get("city"), str) and raw["city"].strip():
        fields["city"] = raw["city"].strip()

    if raw.get("check_in") is not None:
        try:
            check_in = dt.date.fromisoformat(str(raw["check_in"]))
        except ValueError:
            problems.append(f"I could not read the check-in date {raw['check_in']!r}")
        else:
            if check_in < today:
                problems.append(f"the check-in date {check_in} is in the past")
            elif (check_in - today).days > MAX_DAYS_AHEAD:
                problems.append(f"the check-in date {check_in} is too far ahead; prices exist only for the next 11 months")
            else:
                fields["check_in"] = check_in.isoformat()

    for key, low, high in (("nights", 1, 30), ("guests", 1, 10)):
        if raw.get(key) is not None:
            value = _whole(raw[key])
            if value is not None and low <= value <= high:
                fields[key] = value
            else:
                problems.append(f"{key} must be a whole number from {low} to {high}")

    if raw.get("month") is not None:
        month = _month(raw["month"])
        if month is not None and 1 <= month <= 12:
            fields["month"] = month
        else:
            problems.append(f"I could not read the month {raw['month']!r}")
    if fields["month"] is None and fields["check_in"]:
        fields["month"] = dt.date.fromisoformat(fields["check_in"]).month

    price = raw.get("max_price_per_night")
    if isinstance(price, str):
        price = price.strip().lstrip("$").replace(",", "")
        try:
            price = float(price)
        except ValueError:
            pass
    if price is not None:
        if isinstance(price, (int, float)) and not isinstance(price, bool) and 0 < price <= 10_000:
            fields["max_price_per_night"] = float(price)
        else:
            problems.append("the maximum price per night must be a positive amount in US dollars")

    if isinstance(raw.get("preferences"), list):
        fields["preferences"] = [p.strip() for p in raw["preferences"] if isinstance(p, str) and p.strip()]
    return fields, problems


def extract(message: str, collected: dict, history: list[dict], today: dt.date) -> tuple[dict, list[str]]:
    user = json.dumps({
        "today": today.isoformat(),
        "collected_so_far": collected,
        "recent_conversation": [{"role": m["role"], "content": m["content"]} for m in history[-HISTORY_TURNS:]],
        "message": message,
    }, indent=1)
    try:
        raw = json.loads(chat(EXTRACT_SYSTEM, user, json_mode=True))
    except json.JSONDecodeError as e:
        raise LLMError(f"the model did not return valid JSON ({e})") from e
    return validate(raw, today)


def merge(old: dict, new: dict) -> dict:
    """New values win; anything the new message left empty keeps its earlier value."""
    return {key: new.get(key) if new.get(key) not in (None, []) else old.get(key)
            for key in ("intent", *FIELDS)} | {"preferences": new.get("preferences") or old.get("preferences") or []}


# ---- 4. Tasks 2, 4, 6 and 8 ----

def run_outlook(f: dict) -> ToolResult:
    table = task_function("task2_outlook", "get_lists")(f["month"])
    return ToolResult({f"Reported incidents by neighbourhood, {calendar.month_name[f['month']]}": table},
                      [INCIDENT_SOURCE])


def run_hotels(f: dict) -> ToolResult:
    hotels = task_function("task4_hotels", "search")(
        dt.date.fromisoformat(f["check_in"]), f["nights"], f["guests"], f["max_price_per_night"])
    hotels = add_price_age_column(hotels)
    return ToolResult(
        {"Hotels within budget, cheapest first": hotels},
        ["Hotel prices: Xotelo; source and retrieval age are shown per hotel in the table"],
        "Columns: site_prices = nightly price on each booking site; stay_total = the whole stay at the cheapest "
        "site; price_source: live = retrieved for this request, cached = saved from an earlier request; "
        "in_top5_incident_areas = in one of the 5 neighbourhoods with the most reported incidents in the check-in "
        "month; is_cheapest_in_budget = the cheapest hotel within budget; is_cheapest_outside_top5 = the cheapest "
        "hotel outside those 5 neighbourhoods. Name both of those hotels with their nightly prices and sites.",
    )


def run_best_month(f: dict) -> ToolResult:
    table = task_function("task6_best_months", "best_months")()
    return ToolResult({"Months ranked for a visit": table},
                      ["Temperatures: city_temperature.csv (Homework 2/4), 2020-2024", INCIDENT_SOURCE])


def run_places(f: dict) -> ToolResult:
    attractions, neighbourhoods = task_function("task8_attractions", "recommend")(
        f["month"], f["max_price_per_night"])
    month = calendar.month_name[f["month"]]
    return ToolResult(
        {f"Top 10 places to visit, {month}": attractions, f"Top 5 neighbourhoods, {month}": neighbourhoods},
        [OSM_SOURCE, INCIDENT_SOURCE,
         "Hotel prices: Xotelo; source and retrieval time are included with hotel-derived results"],
        "Columns: rank 1 is best in both tables, so follow the ranks; the neighbourhood ranks count hotels within "
        "the budget. avg_incidents = average reported incidents in the neighbourhood that month; hotels_within_1km = "
        "hotels within 1 km of the place; cheapest_hotel and cheapest_hotel_price = the cheapest of those, at any "
        "price; attractions = places in the neighbourhood; hotels_in_budget and median_price = hotels within the "
        "budget and their median nightly price. If the traveler asks where to stay, answer with the neighbourhoods; "
        "use preferences such as museums to pick from the places by kind.")


RUNNERS = {"outlook": run_outlook, "hotels": run_hotels, "best_month": run_best_month, "places": run_places}


# ---- 5. Grounded answer ----

def grounded_answer(message: str, fields: dict, result: ToolResult, earlier: list[str] | None = None) -> str | None:
    """The LLM's answer from `result` only, or None if it fails the number check twice. `earlier` holds the
    traveler's previous messages, so an answer to a follow-up ("July.") still knows what was asked."""
    tables = "\n\n".join(
        f"{name} (CSV):\n{readable(df).drop(columns=NOT_FOR_ANSWER, errors='ignore').to_csv(index=False)}"
        for name, df in result.tables.items())
    data = ((f"Traveler's earlier messages (JSON): {json.dumps(earlier)}\n\n" if earlier else "")
            + f"Traveler's request: {message}\n\nRequest details (JSON): {json.dumps(fields)}\n\n"
            f"Sources: {'; '.join(result.sources)}\n\n"
            + (f"{result.answer_notes}\n\n" if result.answer_notes else "") + tables)
    return grounded_chat(ANSWER_SYSTEM, data)


# ---- The whole turn ----

def respond(message: str, collected: dict, history: list[dict], runners: dict = RUNNERS,
            today: dt.date | None = None) -> Reply:
    """One assistant turn. `collected` is the fields dict from the previous Reply ({} to start)."""
    today = today or dt.date.today()
    try:
        new, problems = extract(message, collected, history, today)
    except LLMError as e:
        return Reply(f"{LLM_DOWN} ({e}). Please try again.", collected)

    if new["intent"] == "out_of_scope":
        return Reply(f"Sorry, I can't help with that. {CAPABILITIES} I never make reservations or take payments.",
                     collected)
    if new["city"] and new["city"].split(",")[0].strip().lower() != CITY.lower():
        return Reply(f"Sorry, SafeStay only covers {CITY}, so I can't help with {new['city']}.", collected)

    fields = merge(collected, new)
    fields["city"] = CITY  # the only city covered; a request that names no city is about it
    notes = "".join(f"Note: {p}. " for p in problems)
    intent = fields["intent"]
    if intent is None:
        return Reply(f"{notes}{CAPABILITIES} What would you like to know?", fields)
    missing = [key for key in REQUIRED[intent] if fields[key] is None]
    if missing:
        asks = [ASK_FOR[key] for key in missing]
        wanted = asks[0] if len(asks) == 1 else f"{', '.join(asks[:-1])} and {asks[-1]}"
        return Reply(f"{notes}To {INTENTS[intent]}, I still need {wanted}.", fields)

    try:
        result = runners[intent](fields)
    except TaskUnavailable as e:
        return Reply(str(e), fields)
    if note := stale_price_note(*result.tables.values()):
        notes += f"Note: {note} "
    try:
        text = grounded_answer(message, fields, result,
                               [m["content"] for m in history[-HISTORY_TURNS:] if m["role"] == "user"])
    except LLMError:
        text = f"{NO_SUMMARY}, so here are the results."
    else:
        if text is None:
            text = "I could not write a summary that uses only numbers from the data, so here are the results."
    return Reply(notes + text, fields, result.tables, result.sources)


# ---- Transcripts (outputs/t5_transcripts.md) ----

TRANSCRIPTS = OUTPUT_DIR / "t5_transcripts.md"
CONVERSATIONS = (
    ("A hotel search with missing details", (
        "Book me something nice in Chicago.",
        "Two adults, two nights from 15 January 2027, under $150 a night.",
        "What are the best places to visit that month?")),
    ("Out of scope: another city and another topic", (
        "What's the safest hotel in Miami?",
        "Then can you book me a dinner table and pay for it with my card?")),
    ("Reported incidents in a month", (
        "I'm visiting Chicago in July. Which areas had the most reported incidents that month?",
        "Which neighbourhoods saw incidents rise the most in December?")),
    ("The best month to visit", (
        "When is the best month to visit Chicago?",)),
    ("Neighbourhoods for museums, with a missing month", (
        "Which neighbourhood is best to stay in for museums, under $200 a night?",
        "July.")),
)


def _cell(value) -> str:
    if isinstance(value, float):
        text = "" if pd.isna(value) else f"{value:g}"
    else:
        text = "" if value is None else str(value)
    return text.replace("|", r"\|").replace("\n", " ")


def markdown_table(table: pd.DataFrame) -> str:
    rows = [list(table.columns), ["---"] * len(table.columns), *table.itertuples(index=False)]
    return "\n".join("| " + " | ".join(map(_cell, row)) + " |" for row in rows)


def record_conversation(messages: tuple[str, ...]) -> list[str]:
    """Markdown for one conversation, run as the Chat page runs it: fields and history carry over."""
    collected, history, lines = {}, [], []
    for message in messages:
        reply = respond(message, collected, history)
        if reply.text.startswith(LLM_DOWN) or NO_SUMMARY in reply.text:
            raise SystemExit(f"Groq did not answer ({message!r}); answers so far are cached, so rerun in a minute. "
                             "Check GROQ_API_KEY if it keeps failing.")
        collected = reply.fields
        history += [{"role": "user", "content": message}, {"role": "assistant", "content": reply.text}]
        lines += [f"**Traveler:** {message}", "", "**SafeStay:**", "", reply.text, "",
                  f"*Details so far:* `{json.dumps(reply.fields)}`", ""]
        for title, table in reply.tables.items():
            lines += [f"*{title}* ({len(table)} rows)", "", markdown_table(readable(table)), ""]
        if reply.sources:
            lines += [f"*Sources:* {'; '.join(reply.sources)}", ""]
    return lines


def write_transcripts() -> None:
    lines = [
        f"# Task 5 transcripts: SafeStay {CITY}", "",
        f"Recorded {dt.datetime.now().astimezone():%Y-%m-%d %H:%M %Z} with `python -m src.task5_assistant`, which "
        "sends each message through `respond()`, the function behind the Chat page of `app.py`. As on that page, "
        "the details collected so far and the conversation carry over from one message to the next.", "",
        f"Answers that come with tables were written by {GROQ_MODEL} from those tables only and passed the number "
        "check; when the check fails twice, the assistant says so and shows only the tables. The tables below each "
        "answer are the ones the Chat page shows, without hotel keys, coordinates and empty columns, and with each "
        "hotel's prices by site as one cell.", "",
    ]
    for number, (title, messages) in enumerate(CONVERSATIONS, start=1):
        lines += [f"## Conversation {number}: {title}", "", *record_conversation(messages)]
    TRANSCRIPTS.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    write_transcripts()
    print(f"Wrote {TRANSCRIPTS.relative_to(ROOT_DIR)} ({len(CONVERSATIONS)} conversations).")


if __name__ == "__main__":
    main()
