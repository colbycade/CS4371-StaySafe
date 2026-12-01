"""Task 4 hotel-result helpers."""

import math

import pandas as pd

from src.utils.geo import haversine_km

NEARBY_RADIUS_KM = 2.0
NEARBY_REQUIRED_COLUMNS = {"hotel_key", "lat", "lon", "cheapest_price"}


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
    nearby = (
        ~selected_mask
        & result["distance_km"].le(NEARBY_RADIUS_KM).to_numpy()
        & prices.notna().to_numpy()
    )
    result = result.loc[nearby].copy()
    result["cheapest_price"] = prices.to_numpy()[nearby]
    return result.sort_values("cheapest_price", kind="stable").reset_index(drop=True)
