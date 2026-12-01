"""Task 4 hotel-result helpers."""

import argparse
import datetime as dt
import hashlib
import json
import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping

import pandas as pd
import requests

from src.config import CACHE_DIR, OUTPUT_DIR, XOTELO_LOCATION_KEY, XOTELO_URL
from src.utils.geo import find_area, haversine_km, load_community_areas
from src.utils.hotel_dates import reference_stay

NEARBY_RADIUS_KM = 2.0
NEARBY_REQUIRED_COLUMNS = {"hotel_key", "lat", "lon", "cheapest_price"}
HOTEL_LIST_LIMIT = 60
MIN_HOTEL_LISTINGS = 50
HOTEL_RATE_OFFER_COLUMNS = [
    "hotel_key",
    "site_code",
    "site_name",
    "nightly_price",
    "stay_total",
    "currency",
    "tax",
]
HOTEL_RATE_COLUMNS = [
    *HOTEL_RATE_OFFER_COLUMNS,
    "price_source",
    "retrieved_at",
    "price_warning",
]
HOTEL_INVENTORY_COLUMNS = [
    "hotel_key",
    "name",
    "lat",
    "lon",
    "neighbourhood",
    "site_prices",
    "cheapest_site",
    "cheapest_price",
    "stay_total",
    "price_source",
    "retrieved_at",
    "price_warning",
]
XOTELO_CACHE_DIR = CACHE_DIR / "xotelo"
XOTELO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
XOTELO_MIN_INTERVAL_SECONDS = 1.0
# Share the throttle across requests from concurrent Streamlit sessions in this process.
_last_xotelo_call = 0.0
_xotelo_lock = threading.Lock()


class XoteloAPIError(RuntimeError):
    """Xotelo failed or returned a response unusable for the requested Task 4 operation."""


@dataclass(frozen=True)
class XoteloResponse:
    """One API response; warning is set only when a failed refresh uses cached data."""

    payload: dict[str, Any]
    source: Literal["live", "cached"]
    retrieved_at: str
    warning: str | None = None


def hotel_price_metadata(response: XoteloResponse) -> dict[str, str | None]:
    """Return the per-hotel columns to copy from a rates response into the hotel DataFrame."""
    return {
        "price_source": response.source,
        "retrieved_at": response.retrieved_at,
        "price_warning": response.warning,
    }


def _xotelo_cache_path(endpoint: str, params: Mapping[str, str | int]) -> Path:
    # Sort keys so equivalent requests map to the same cache entry regardless of parameter order.
    request_key = json.dumps(
        {"endpoint": endpoint, "params": dict(params)},
        sort_keys=True,
        separators=(",", ":"),
    )
    # Hash the request to keep cache filenames short and filesystem-friendly.
    digest = hashlib.sha256(request_key.encode("utf-8")).hexdigest()
    return XOTELO_CACHE_DIR / f"{digest}.json"


def _read_xotelo_cache(path: Path, warning: str | None = None) -> XoteloResponse:
    entry = json.loads(path.read_text(encoding="utf-8"))
    # Mark this call as cached while retaining when the underlying response was retrieved.
    return XoteloResponse(
        payload=entry["payload"],
        source="cached",
        retrieved_at=entry["retrieved_at"],
        warning=warning,
    )


def xotelo_get(
    endpoint: Literal["list", "rates"],
    params: Mapping[str, str | int],
    *,
    refresh: bool = False,
) -> XoteloResponse:
    """Get one Xotelo response, caching by endpoint and exact query parameters.

    Set `refresh=True` to try the API before using cache. If that request fails, a matching
    cached response is returned. Live requests are serialized and throttled to at least one
    second apart; cache hits do not wait.
    """
    global _last_xotelo_call
    path = _xotelo_cache_path(endpoint, params)
    if not refresh and path.exists():
        return _read_xotelo_cache(path)

    # Recheck after locking so simultaneous cache misses don't duplicate the same API request.
    with _xotelo_lock:
        if not refresh and path.exists():
            return _read_xotelo_cache(path)

        wait = XOTELO_MIN_INTERVAL_SECONDS - (time.monotonic() - _last_xotelo_call)
        if wait > 0:
            time.sleep(wait)

        try:
            try:
                response = requests.get(
                    f"{XOTELO_URL.rstrip('/')}/{endpoint}",
                    params=dict(params),
                    timeout=30,
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise XoteloAPIError("Xotelo returned a non-object JSON response")
                if payload.get("error"):
                    raise XoteloAPIError(f"Xotelo {endpoint} request failed: {payload['error']}")
            except (requests.RequestException, XoteloAPIError) as e:
                if path.exists():
                    return _read_xotelo_cache(
                        path,
                        warning=f"Xotelo request failed; using cached data ({e}).",
                    )
                raise XoteloAPIError(
                    f"Xotelo {endpoint} unavailable and no matching cached response exists: {e}"
                ) from e
        finally:
            # Throttle from the end of the request, including requests that fail.
            _last_xotelo_call = time.monotonic()

        retrieved_at = dt.datetime.now(dt.timezone.utc).isoformat()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(
                {
                    "endpoint": endpoint,
                    "params": dict(params),
                    "payload": payload,
                    "retrieved_at": retrieved_at,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        # Replace atomically so an interrupted write cannot leave a partial cache entry.
        temporary_path.replace(path)
        return XoteloResponse(payload=payload, source="live", retrieved_at=retrieved_at)


def load_hotel_listings() -> pd.DataFrame:
    """Load at least 50 Chicago hotels with coordinates and community-area names."""
    response = xotelo_get(
        "list",
        {"location_key": XOTELO_LOCATION_KEY, "limit": HOTEL_LIST_LIMIT},
    )
    result = response.payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("list"), list):
        raise XoteloAPIError("Xotelo list response is missing result.list")

    areas = load_community_areas()
    rows = []
    seen_keys = set()
    for hotel in result["list"]:
        if not isinstance(hotel, dict) or hotel.get("accommodation_type") != "Hotel":
            continue
        hotel_key, name = hotel.get("key"), hotel.get("name")
        geo = hotel.get("geo")
        if (
            not isinstance(hotel_key, str)
            or not hotel_key.strip()
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(geo, dict)
        ):
            continue
        try:
            lat, lon = float(geo["latitude"]), float(geo["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            continue
        area_number = find_area(areas, lon, lat)
        if area_number is None or hotel_key in seen_keys:
            continue

        seen_keys.add(hotel_key)
        rows.append(
            {
                "hotel_key": hotel_key,
                "name": name,
                "lat": lat,
                "lon": lon,
                "neighbourhood": areas[area_number]["name"],
            }
        )

    if len(rows) < MIN_HOTEL_LISTINGS:
        raise XoteloAPIError(
            f"Xotelo returned {len(rows)} usable Chicago hotels; at least {MIN_HOTEL_LISTINGS} are required"
        )
    return pd.DataFrame(rows, columns=["hotel_key", "name", "lat", "lon", "neighbourhood"])


def get_hotel_rates(
    hotel_key: str,
    check_in: dt.date,
    nights: int,
    guests: int,
    *,
    refresh: bool = False,
) -> pd.DataFrame:
    """Return one row per available booking-site rate for one hotel and stay.

    Xotelo rates are per room per night. `stay_total` multiplies that rate by the
    requested nights; tax is retained separately as returned by the API.
    """
    rates, response = _fetch_hotel_rates(hotel_key, check_in, nights, guests, refresh=refresh)
    for column, value in hotel_price_metadata(response).items():
        rates[column] = value
    return rates[HOTEL_RATE_COLUMNS]


def _fetch_hotel_rates(
    hotel_key: str,
    check_in: dt.date,
    nights: int,
    guests: int,
    *,
    refresh: bool,
) -> tuple[pd.DataFrame, XoteloResponse]:
    """Fetch and parse site rates while retaining response metadata for empty-rate cases."""
    if not isinstance(hotel_key, str) or not hotel_key.strip():
        raise ValueError("hotel_key must be a non-empty string")
    if not isinstance(check_in, dt.date) or isinstance(check_in, dt.datetime):
        raise TypeError("check_in must be a date")
    if not isinstance(nights, int) or isinstance(nights, bool) or not 1 <= nights <= 30:
        raise ValueError("nights must be an integer from 1 to 30")
    if not isinstance(guests, int) or isinstance(guests, bool) or not 1 <= guests <= 32:
        raise ValueError("guests must be an integer from 1 to 32")

    check_out = check_in + dt.timedelta(days=nights)
    response = xotelo_get(
        "rates",
        {
            "hotel_key": hotel_key,
            "chk_in": check_in.isoformat(),
            "chk_out": check_out.isoformat(),
            "rooms": 1,
            "adults": guests,
            "currency": "USD",
        },
        refresh=refresh,
    )
    result = response.payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("rates"), list):
        raise XoteloAPIError("Xotelo rates response is missing result.rates")

    rows = []
    for offer in result["rates"]:
        if not isinstance(offer, dict):
            raise XoteloAPIError("Xotelo returned a malformed booking-site rate")
        site_code, site_name, rate = offer.get("code"), offer.get("name"), offer.get("rate")
        if not isinstance(site_code, str) or not isinstance(site_name, str):
            raise XoteloAPIError("Xotelo returned a rate without a booking-site code or name")
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
            raise XoteloAPIError(f"Xotelo returned an invalid rate for {site_name}")
        nightly_price = float(rate)
        rows.append(
            {
                "hotel_key": hotel_key,
                "site_code": site_code,
                "site_name": site_name,
                "nightly_price": nightly_price,
                "stay_total": nightly_price * nights,
                "currency": result.get("currency", "USD"),
                "tax": offer.get("tax"),
            }
        )
    return pd.DataFrame(rows, columns=HOTEL_RATE_OFFER_COLUMNS), response


def get_hotel_inventory(
    check_in: dt.date,
    nights: int,
    guests: int,
    *,
    refresh: bool = False,
) -> pd.DataFrame:
    """Return all listed hotels with site rates and per-hotel response metadata.

    `cheapest_price` is the lowest nightly rate; `stay_total` is that offer multiplied
    by the requested nights. Hotels with no returned rates remain in the inventory.
    """
    rows = []
    for hotel in load_hotel_listings().to_dict("records"):
        rates, response = _fetch_hotel_rates(
            hotel["hotel_key"],
            check_in,
            nights,
            guests,
            refresh=refresh,
        )
        rates = rates.sort_values("nightly_price", kind="stable")
        cheapest = rates.iloc[0] if not rates.empty else None
        rows.append(
            {
                **hotel,
                "site_prices": rates[
                    ["site_code", "site_name", "nightly_price", "stay_total", "currency", "tax"]
                ].to_dict("records"),
                "cheapest_site": cheapest["site_name"] if cheapest is not None else None,
                "cheapest_price": cheapest["nightly_price"] if cheapest is not None else None,
                "stay_total": cheapest["stay_total"] if cheapest is not None else None,
                **hotel_price_metadata(response),
            }
        )
    return pd.DataFrame(rows, columns=HOTEL_INVENTORY_COLUMNS)


def _top_five_incident_neighbourhoods(month: int) -> set[str]:
    from src.task2_outlook import MOST, get_lists

    monthly_lists = get_lists(month)
    if not {"list", "neighbourhood"}.issubset(monthly_lists.columns):
        raise ValueError("Task 2 results are missing list or neighbourhood columns")
    top_five = set(
        monthly_lists.loc[
            monthly_lists["list"].eq(MOST), "neighbourhood"
        ].dropna()
    )
    if len(top_five) != 5:
        raise ValueError(
            "Task 2 must return exactly five distinct neighbourhoods "
            "in its most-reported-incidents list"
        )
    return top_five


def search(
    check_in: dt.date,
    nights: int,
    guests: int,
    max_price: float,
) -> pd.DataFrame:
    """Return in-budget hotels with Task 2 top-five membership and cheapest-option flags."""
    if not isinstance(check_in, dt.date) or isinstance(check_in, dt.datetime):
        raise TypeError("check_in must be a date")
    if (
        isinstance(max_price, bool)
        or not isinstance(max_price, (int, float))
        or not math.isfinite(max_price)
        or max_price <= 0
    ):
        raise ValueError("max_price must be a finite positive amount")

    top_five = _top_five_incident_neighbourhoods(check_in.month)
    hotels = get_hotel_inventory(check_in, nights, guests)
    affordable = hotels.loc[
        hotels["cheapest_price"].notna() & hotels["cheapest_price"].le(max_price)
    ].sort_values("cheapest_price", kind="stable").reset_index(drop=True)
    affordable["in_top5_incident_areas"] = affordable["neighbourhood"].isin(top_five)
    affordable["is_cheapest_in_budget"] = False
    affordable["is_cheapest_outside_top5"] = False

    if not affordable.empty:
        affordable.loc[0, "is_cheapest_in_budget"] = True
        outside_top_five = affordable.index[~affordable["in_top5_incident_areas"]]
        if len(outside_top_five):
            affordable.loc[outside_top_five[0], "is_cheapest_outside_top5"] = True
    return affordable


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _hotel_csv_frame(hotels: pd.DataFrame) -> pd.DataFrame:
    result = hotels.copy()
    if "site_prices" in result:
        result["site_prices"] = result["site_prices"].map(
            lambda offers: json.dumps(_json_safe(offers), separators=(",", ":"), allow_nan=False)
        )
    return result


def write_outputs(month: int, max_price: float = 200.0, *, refresh: bool = False) -> tuple[Path, Path]:
    """Write the full priced inventory and nearby examples for two selected hotels."""
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month must be an integer from 1 to 12")
    if (
        isinstance(max_price, bool)
        or not isinstance(max_price, (int, float))
        or not math.isfinite(max_price)
        or max_price <= 0
    ):
        raise ValueError("max_price must be a finite positive amount")

    top_five = _top_five_incident_neighbourhoods(month)
    check_in, _, nights, guests = reference_stay(month)
    hotels = get_hotel_inventory(check_in, nights, guests, refresh=refresh)

    prices = pd.to_numeric(hotels["cheapest_price"], errors="coerce")
    hotels = hotels.copy()
    hotels["in_top5_incident_areas"] = hotels["neighbourhood"].isin(top_five)
    hotels["within_budget"] = prices.notna() & prices.le(max_price)
    hotels["is_cheapest_in_budget"] = False
    hotels["is_cheapest_outside_top5"] = False

    priced = hotels.loc[prices.notna()].sort_values("cheapest_price", kind="stable")
    affordable = priced.loc[priced["cheapest_price"].le(max_price)]
    if not affordable.empty:
        hotels.loc[affordable.index[0], "is_cheapest_in_budget"] = True
        affordable_outside_top5 = affordable.loc[~affordable["in_top5_incident_areas"]]
        if not affordable_outside_top5.empty:
            hotels.loc[affordable_outside_top5.index[0], "is_cheapest_outside_top5"] = True

    selected_keys = []
    if not affordable.empty:
        selected_keys.append(affordable.iloc[0]["hotel_key"])
        if not affordable_outside_top5.empty:
            second = affordable_outside_top5.iloc[0]["hotel_key"]
            if second not in selected_keys:
                selected_keys.append(second)
    if len(selected_keys) < 2:
        selected_keys.extend(
            key for key in priced["hotel_key"] if key not in selected_keys
        )
    selected_keys = selected_keys[:2]
    if len(selected_keys) < 2:
        raise XoteloAPIError("At least two hotels with returned prices are needed for nearby examples")

    nearby_frames = []
    for selected_key in selected_keys:
        selected = hotels.loc[hotels["hotel_key"].eq(selected_key)].iloc[0]
        nearby = find_nearby_hotels(hotels, selected_key)
        nearby.insert(0, "selected_hotel_name", selected["name"])
        nearby.insert(0, "selected_hotel_key", selected_key)
        nearby_frames.append(nearby)
    nearby_output = pd.concat(nearby_frames, ignore_index=True)

    hotels_path = OUTPUT_DIR / "t4_hotels.csv"
    nearby_path = OUTPUT_DIR / "t4_nearby.csv"
    _hotel_csv_frame(hotels).to_csv(hotels_path, index=False)
    _hotel_csv_frame(nearby_output).to_csv(nearby_path, index=False)
    return hotels_path, nearby_path


def load_hotels(month: int) -> pd.DataFrame:
    """Load every hotel with prices for the configured reference stay in `month`."""
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month must be an integer from 1 to 12")
    check_in, _, nights, guests = reference_stay(month)
    return get_hotel_inventory(check_in, nights, guests)


def find_nearby_hotels(hotels: pd.DataFrame, selected_hotel_key: str) -> pd.DataFrame:
    """Return priced alternatives within 2 km, cheapest first.

    `hotels` must be the full priced inventory for the selected stay, not a budget-filtered
    search result. The selected hotel is excluded; output retains its input columns and adds
    `distance_km`.
    """
    missing_columns = NEARBY_REQUIRED_COLUMNS.difference(hotels.columns)
    if missing_columns:
        raise ValueError(f"hotels is missing required columns: {', '.join(sorted(missing_columns))}")
    if not isinstance(selected_hotel_key, str) or not selected_hotel_key:
        raise ValueError("selected_hotel_key must be a non-empty string")
    if hotels["hotel_key"].isna().any() or hotels["hotel_key"].duplicated().any():
        raise ValueError("hotels must contain a unique, non-null hotel_key for each row")

    selected_mask = hotels["hotel_key"].eq(selected_hotel_key).to_numpy()
    if not selected_mask.any():
        raise ValueError(f"selected hotel key was not found: {selected_hotel_key}")
    selected_position = int(selected_mask.argmax())

    coordinates = hotels[["lat", "lon"]].apply(pd.to_numeric, errors="coerce")
    if coordinates.isna().any().any():
        raise ValueError("every hotel must have valid latitude and longitude coordinates")
    if not coordinates["lat"].between(-90, 90).all() or not coordinates["lon"].between(-180, 180).all():
        raise ValueError("hotel coordinates are outside valid latitude/longitude ranges")

    prices = pd.to_numeric(hotels["cheapest_price"], errors="coerce")
    invalid_prices = hotels["cheapest_price"].notna() & prices.isna()
    if invalid_prices.any() or not prices.dropna().map(math.isfinite).all():
        raise ValueError("cheapest_price values must be finite numbers or missing")

    selected_lat, selected_lon = coordinates.iloc[selected_position]
    distances = [
        haversine_km(selected_lat, selected_lon, lat, lon)
        for lat, lon in coordinates.itertuples(index=False, name=None)
    ]
    result = hotels.copy()
    result["distance_km"] = distances
    # Nearby results exclude the selection and hotels without a returned price.
    nearby = (
        ~selected_mask
        & result["distance_km"].le(NEARBY_RADIUS_KM).to_numpy()
        & prices.notna().to_numpy()
    )
    result = result.loc[nearby].copy()
    result["cheapest_price"] = prices.to_numpy()[nearby]
    return result.sort_values("cheapest_price", kind="stable").reset_index(drop=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the Task 4 hotel CSV deliverables.")
    parser.add_argument("month", nargs="?", type=int, default=dt.date.today().month)
    parser.add_argument("--max-price", type=float, default=200.0, help="Nightly USD budget (default: 200)")
    parser.add_argument("--refresh", action="store_true", help="Refresh live Xotelo rates before using cache")
    args = parser.parse_args()
    hotels_path, nearby_path = write_outputs(args.month, args.max_price, refresh=args.refresh)
    print(f"Wrote {hotels_path}")
    print(f"Wrote {nearby_path}")


if __name__ == "__main__":
    main()
