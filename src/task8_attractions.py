import argparse
import calendar
import datetime as dt
import hashlib
import json
import math
import time

import pandas as pd
import requests

from src import task2_outlook as task2
from src import task4_hotels as task4
from src.config import CACHE_DIR, CITY, END_YEAR, GROQ_MODEL, OUTPUT_DIR, OVERPASS_URL, START_YEAR
from src.task5_assistant import TaskUnavailable
from src.utils.geo import find_area, haversine_km, load_community_areas
from src.utils.hotel_dates import reference_stay
from src.utils.llm import LLMError, grounded_chat

TOP_ATTRACTIONS, TOP_NEIGHBOURHOODS = 10, 5
MIN_ATTRACTIONS = 30
HOTEL_RADIUS_KM = 1.0
HOTEL_CAP = 5  # more hotels than this add nothing to a score
TOURISM_KINDS = ("museum", "gallery", "viewpoint", "zoo", "aquarium", "theme_park", "attraction")
HALF_KINDS = ("park", "gallery")
CLOSED_ACCESS = ("private", "no")

ATTRACTION_WEIGHTS = {"wiki": 0.45, "kind": 0.15, "info": 0.15, "hotels": 0.10, "fewer": 0.15}
NEIGHBOURHOOD_WEIGHTS = {"attractions": 0.35, "hotels": 0.25, "price": 0.15, "fewer": 0.25}
WIKI_POINTS = {"wikipedia": 1.0, "wikidata": 0.5, "none": 0.0}

OVERPASS_CACHE = CACHE_DIR / "overpass"
OVERPASS_CACHE.mkdir(parents=True, exist_ok=True)
HEADERS = {"User-Agent": "student-trip-planner/1.0"}  
MIN_INTERVAL_SECONDS = 1.0
RETRY_WAIT_SECONDS = 10.0
_last_call = 0.0

SUMMARY_SYSTEM = f"""You write short, traveler-friendly summaries for SafeStay, a trip planner for {CITY}.
The user message holds two ranked tables (CSV) for one month: places to visit and neighbourhoods to stay in or explore.
Rules:
- Use only numbers from the user message; you may round them. Do not calculate new numbers (no sums,
  differences or percentages) and do not number list items.
- Describe places only with facts from the tables.
- Say "reported incidents". Never call a place safe, unsafe or dangerous, and never mention demographics.
- Mention that busy areas with many residents, workers or visitors report more incidents.
- Say that hotel prices are reference prices. Do not offer to book.
- At most 150 words: plain text or a short bulleted list."""


def overpass_get(query: str, refresh: bool = False) -> tuple[list[dict], str]:
    global _last_call
    path = OVERPASS_CACHE / f"{hashlib.sha256(query.encode()).hexdigest()}.json"
    if path.exists() and not refresh:
        entry = json.loads(path.read_text(encoding="utf-8"))
        return entry["payload"]["elements"], entry["retrieved_at"]

    error = None
    for attempt in range(2):
        wait = (RETRY_WAIT_SECONDS if attempt else MIN_INTERVAL_SECONDS) - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            response = requests.post(OVERPASS_URL, data={"data": query}, headers=HEADERS, timeout=120)
            response.raise_for_status()
            payload = response.json()
            # Overpass reports a timeout as HTTP 200 with a "remark" and partial elements.
            if "elements" not in payload or payload.get("remark"):
                raise ValueError(payload.get("remark", "no elements in the response"))
        except (requests.RequestException, ValueError) as e:
            error = e
        else:
            retrieved_at = dt.datetime.now(dt.timezone.utc).isoformat()
            path.write_text(json.dumps({"query": query, "payload": payload, "retrieved_at": retrieved_at}),
                            encoding="utf-8")
            return payload["elements"], retrieved_at
        finally:
            _last_call = time.monotonic()

    if path.exists():
        entry = json.loads(path.read_text(encoding="utf-8"))
        print(f"Overpass failed ({error}); using the response cached at {entry['retrieved_at']}.")
        return entry["payload"]["elements"], entry["retrieved_at"]
    raise TaskUnavailable("Sorry, OpenStreetMap is not answering right now and no saved places exist yet. "
                          "Please try again in a few minutes.")


def build_queries(areas: dict[int, dict]) -> list[str]:
    """Two small Overpass queries (tourism places, named parks) over the bounding box of the community areas."""
    boxes = [area["bbox"] for area in areas.values()]
    south, west = min(b[1] for b in boxes), min(b[0] for b in boxes)
    north, east = max(b[3] for b in boxes), max(b[2] for b in boxes)
    box = f"({south:.4f},{west:.4f},{north:.4f},{east:.4f})"
    filters = (f'["tourism"~"^({"|".join(TOURISM_KINDS)})$"]["name"]', '["leisure"="park"]["name"]')
    return [f"[out:json][timeout:90];nwr{f}{box};out center tags;" for f in filters]


def parse_element(element: dict, areas: dict[int, dict]) -> dict | None:
    """One attraction row, or None if it has no name or coordinates, is closed to visitors or is outside the city."""
    tags = element.get("tags", {})
    point = element if "lat" in element else element.get("center", {})  # `out center`: ways and relations
    name = tags.get("name", "").strip()
    if not name or "lat" not in point or tags.get("access") in CLOSED_ACCESS or name.lower().startswith("(closed)"):
        return None
    number = find_area(areas, point["lon"], point["lat"])
    if number is None:
        return None
    kind = tags["tourism"] if tags.get("tourism") in TOURISM_KINDS else "park"
    wiki = "wikipedia" if "wikipedia" in tags else "wikidata" if "wikidata" in tags else "none"
    return {"name": name, "kind": kind, "neighbourhood": areas[number]["name"], "lat": point["lat"],
            "lon": point["lon"], "has_wikipedia": wiki != "none", "wiki_tag": wiki,
            "has_website": "website" in tags or "contact:website" in tags, "has_hours": "opening_hours" in tags}


def load_attractions(refresh: bool = False) -> tuple[pd.DataFrame, str]:
    areas = load_community_areas()
    elements, times = [], []
    for query in build_queries(areas):
        found, retrieved_at = overpass_get(query, refresh)
        elements += found
        times.append(retrieved_at)
    rows = [row for row in (parse_element(e, areas) for e in elements) if row]
    if len(rows) < MIN_ATTRACTIONS:
        raise TaskUnavailable(f"OpenStreetMap returned only {len(rows)} usable places; {MIN_ATTRACTIONS} are needed.")
    table = pd.DataFrame(rows)
    table = (table.assign(points=table["wiki_tag"].map(WIKI_POINTS))
             .sort_values("points", ascending=False, kind="stable")
             .drop_duplicates(["name", "neighbourhood"]).drop(columns="points")
             .sort_values(["name", "neighbourhood"], ignore_index=True))
    return table, min(times)


def get_hotels(month: int) -> pd.DataFrame:
    try:
        hotels = task4.load_hotels(month)
    except task4.XoteloAPIError as e:
        path = OUTPUT_DIR / "t4_hotels.csv"
        if not path.exists():
            raise TaskUnavailable(f"Sorry, hotel prices are not available right now ({e}).") from e
        hotels = pd.read_csv(path)
        hotels["price_source"] = "cached"
        hotels["price_warning"] = "Xotelo unavailable; saved Task 4 prices, possibly for other dates."
    hotels = hotels.copy()
    hotels["cheapest_price"] = pd.to_numeric(hotels["cheapest_price"], errors="coerce")
    return hotels


def fewer_is_better(values: pd.Series) -> pd.Series:
    spread = values.max() - values.min()
    return (values.max() - values) / spread if spread > 0 else pd.Series(1.0, index=values.index)


def weighted(parts: pd.DataFrame, weights: dict[str, float]) -> pd.Series:
    return 100 * sum(weight * parts[name] for name, weight in weights.items())


def rank_rows(table: pd.DataFrame, by: list[str], ascending: list[bool]) -> pd.DataFrame:
    table = table.sort_values(by, ascending=ascending, ignore_index=True)
    return table.assign(rank=table.index + 1)


def incident_levels(month: int) -> pd.DataFrame:
    levels = task2.get_levels(month)[["neighbourhood", "avg_incidents"]]
    return levels.assign(fewer=fewer_is_better(levels["avg_incidents"]))


def price_labels(hotels: pd.DataFrame) -> dict:
    warnings = hotels["price_warning"].dropna()
    return {"price_source": "live" if (hotels["price_source"] == "live").all() else "cached",
            "retrieved_at": hotels["retrieved_at"].min(),
            "price_warning": warnings.iloc[0] if len(warnings) else None}


NO_PRICE = {"price_source": None, "retrieved_at": None, "price_warning": None}


def nearby_hotels(lat: float, lon: float, hotels: pd.DataFrame) -> dict:
    distances = [haversine_km(lat, lon, h_lat, h_lon) for h_lat, h_lon in zip(hotels["lat"], hotels["lon"])]
    near = hotels[[d <= HOTEL_RADIUS_KM for d in distances]]
    priced = near.dropna(subset=["cheapest_price"]).sort_values("cheapest_price", kind="stable")
    if priced.empty:
        return {"hotels_within_1km": len(near), "cheapest_hotel": None, "cheapest_hotel_price": None, **NO_PRICE}
    return {"hotels_within_1km": len(near), "cheapest_hotel": priced["name"].iloc[0],
            "cheapest_hotel_price": priced["cheapest_price"].iloc[0], **price_labels(priced.head(1))}


def rank_attractions(attractions: pd.DataFrame, hotels: pd.DataFrame, levels: pd.DataFrame) -> pd.DataFrame:
    context = pd.DataFrame([nearby_hotels(lat, lon, hotels) for lat, lon in zip(attractions["lat"],
                                                                                attractions["lon"])])
    table = pd.concat([attractions, context], axis=1).merge(levels, on="neighbourhood", how="left")
    parts = pd.DataFrame({
        "wiki": table["wiki_tag"].map(WIKI_POINTS),
        "kind": (table["kind"].isin(HALF_KINDS) & (table["wiki_tag"] != "wikipedia")).map({True: 0.5, False: 1.0}),
        "info": (table["has_website"].astype(float) + table["has_hours"]) / 2,
        "hotels": table["hotels_within_1km"].clip(upper=HOTEL_CAP) / HOTEL_CAP,
        "fewer": table["fewer"],
    })
    table["score"] = weighted(parts, ATTRACTION_WEIGHTS).round(6)  # so float noise cannot break a tie
    table = rank_rows(table, ["score", "hotels_within_1km", "name"], [False, False, True])
    table = table[["rank", "name", "kind", "neighbourhood", "score", "has_wikipedia", "wiki_tag", "has_website",
                   "has_hours", "avg_incidents", "hotels_within_1km", "cheapest_hotel", "cheapest_hotel_price",
                   "price_source", "retrieved_at", "price_warning", "lat", "lon"]]
    return table.round({"score": 1, "avg_incidents": 1, "cheapest_hotel_price": 2})


def rank_neighbourhoods(attractions: pd.DataFrame, hotels: pd.DataFrame, levels: pd.DataFrame,
                        max_price: float | None) -> pd.DataFrame:
    affordable = hotels.dropna(subset=["cheapest_price"])
    if max_price is not None:
        affordable = affordable[affordable["cheapest_price"] <= max_price]
    table = levels.copy()
    table["attractions"] = table["neighbourhood"].map(attractions["neighbourhood"].value_counts()).fillna(0).astype(int)
    by_area = {name: rows for name, rows in affordable.groupby("neighbourhood")}
    stays = [{"hotels_in_budget": len(by_area[name]), "median_price": by_area[name]["cheapest_price"].median(),
              **price_labels(by_area[name])} if name in by_area
             else {"hotels_in_budget": 0, "median_price": None, **NO_PRICE} for name in table["neighbourhood"]]
    table = pd.concat([table, pd.DataFrame(stays)], axis=1)
    table["median_price"] = pd.to_numeric(table["median_price"])
    log_count = table["attractions"].map(math.log1p)
    parts = pd.DataFrame({
        "attractions": log_count / log_count.max(),
        "hotels": table["hotels_in_budget"].clip(upper=HOTEL_CAP) / HOTEL_CAP,
        "price": fewer_is_better(table["median_price"]).where(table["median_price"].notna(), 0.0),
        "fewer": table["fewer"],
    })
    table["score"] = weighted(parts, NEIGHBOURHOOD_WEIGHTS).round(6)
    table = rank_rows(table, ["score", "attractions", "neighbourhood"], [False, False, True])
    table = table[["rank", "neighbourhood", "score", "attractions", "avg_incidents", "hotels_in_budget",
                   "median_price", "price_source", "retrieved_at", "price_warning"]]
    return table.round({"score": 1, "avg_incidents": 1, "median_price": 2})


def rankings(month: int, max_price: float | None, refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    if isinstance(month, bool) or month not in range(1, 13):
        raise ValueError("month must be an integer from 1 to 12")
    attractions, retrieved_at = load_attractions(refresh)
    hotels, levels = get_hotels(month), incident_levels(month)
    return (rank_attractions(attractions, hotels, levels),
            rank_neighbourhoods(attractions, hotels, levels, max_price), retrieved_at)


def recommend(month: int, max_price: float | None) -> tuple[pd.DataFrame, pd.DataFrame]:
    attractions, neighbourhoods, _ = rankings(month, max_price)
    return attractions.head(TOP_ATTRACTIONS), neighbourhoods.head(TOP_NEIGHBOURHOODS)


def summarise(month: int, attractions: pd.DataFrame, neighbourhoods: pd.DataFrame) -> str | None:
    name = calendar.month_name[month]
    hidden = ["lat", "lon", "price_source", "retrieved_at", "price_warning"]
    places = attractions.drop(columns=hidden, errors="ignore")
    areas = neighbourhoods.drop(columns=hidden, errors="ignore")
    data = (
        f"Month: {name}. avg_incidents = average reported incidents in the neighbourhood in {name}, "
        f"{START_YEAR}-{END_YEAR}, from {CITY} Data Portal crime reports. Prices are US dollars per night.\n"
        "Places: has_wikipedia = listed in Wikipedia or Wikidata; has_website and has_hours = OpenStreetMap lists a "
        "website or opening hours; hotels_within_1km = hotels within 1 km; "
        "cheapest_hotel and cheapest_hotel_price = the cheapest of those.\n"
        "Neighbourhoods: attractions = number of attractions; hotels_in_budget = hotels within the traveler's "
        "budget; median_price = their median nightly price. score: higher is better; rank 1 is best.\n\n"
        f"Places to visit (CSV):\n{places.to_csv(index=False)}\n"
        f"Neighbourhoods (CSV):\n{areas.to_csv(index=False)}"
    )
    return grounded_chat(SUMMARY_SYSTEM, data)


def write_outputs(month: int, max_price: float | None, refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    name = calendar.month_name[month]
    all_attractions, all_neighbourhoods, osm_time = rankings(month, max_price, refresh)
    all_attractions.to_csv(OUTPUT_DIR / f"t8_attractions_{name.lower()}.csv", index=False)
    all_neighbourhoods.to_csv(OUTPUT_DIR / f"t8_neighbourhoods_{name.lower()}.csv", index=False)
    attractions, neighbourhoods = all_attractions.head(TOP_ATTRACTIONS), all_neighbourhoods.head(TOP_NEIGHBOURHOODS)
    try:
        summary = summarise(month, attractions, neighbourhoods)
    except LLMError as e:
        return attractions, neighbourhoods, f"(summary not written: {e})"

    if summary is None:
        body = "No summary: the model's answer failed the number check on both attempts, so only the tables are shown."
    else:
        body = (f"{summary}\n\nNumber check: passed. Every number above appears in the {len(attractions)} places and "
                f"{len(neighbourhoods)} neighbourhoods sent to {GROQ_MODEL}.")
    check_in, check_out, nights, guests = reference_stay(month)
    budget = "any price" if max_price is None else f"up to ${max_price:,.0f} per night"
    times = pd.concat([attractions["retrieved_at"], neighbourhoods["retrieved_at"]]).dropna()
    prices = f"retrieved {times.min()} to {times.max()}" if len(times) else "none available"
    warnings = pd.concat([attractions["price_warning"], neighbourhoods["price_warning"]]).dropna().unique()
    (OUTPUT_DIR / f"t8_summary_{name.lower()}.md").write_text(
        f"# Places to visit and neighbourhoods in {CITY}, {name}\n\n{body}\n\n"
        f"- Places: © OpenStreetMap contributors (ODbL), Overpass API, retrieved {osm_time}.\n"
        f"- Reported incidents: {CITY} Data Portal crime reports {START_YEAR}-{END_YEAR} (Task 1 table).\n"
        f"- Hotel prices: Xotelo, {prices}; reference stay {check_in} to {check_out}, {nights} nights, "
        f"{guests} guests; budget {budget}.\n" + "".join(f"- Price warning: {w}\n" for w in warnings),
        encoding="utf-8")
    return attractions, neighbourhoods, summary or "(summary rejected by the number check)"


def main() -> None:
    parser = argparse.ArgumentParser(description="Task 8: places to visit and neighbourhoods for one month.")
    parser.add_argument("months", nargs="*", type=int, choices=range(1, 13), default=[1, 7], metavar="MONTH")
    parser.add_argument("--max-price", type=float, default=200.0, help="nightly USD budget (default: 200)")
    parser.add_argument("--refresh", action="store_true", help="try Overpass before its cached response")
    args = parser.parse_args()
    shown = ["rank", "name", "kind", "neighbourhood", "score", "wiki_tag", "avg_incidents", "hotels_within_1km",
             "cheapest_hotel_price"]
    for month in args.months:
        attractions, neighbourhoods, status = write_outputs(month, args.max_price, args.refresh)
        print(f"== {calendar.month_name[month]} ==")
        print(attractions[shown].to_string(index=False), end="\n\n")
        print(neighbourhoods.drop(columns=["price_source", "retrieved_at", "price_warning"]).to_string(index=False))
        print(f"\n{status}\n")


if __name__ == "__main__":
    main()
