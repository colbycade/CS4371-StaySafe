"""Geographic distance and community-area lookup helpers."""

import json
import math
from pathlib import Path

from src.config import COMMUNITY_AREAS

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance between two latitude/longitude points in kilometres."""
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1_rad)
        * math.cos(lat2_rad)
        * math.sin(delta_lon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def load_community_areas(path: Path = COMMUNITY_AREAS) -> dict[int, dict]:
    """Read the community-area GeoJSON into {area number: {"name", "bbox", "rings"}}.

    `rings` holds every outer boundary and hole of the (multi)polygon as (lon, lat) tuples;
    `bbox` is (min lon, min lat, max lon, max lat) for a cheap pre-check.
    """
    areas = {}
    for feature in json.loads(path.read_text())["features"]:
        geometry = feature["geometry"]
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        rings = [[(float(x), float(y)) for x, y in ring] for polygon in polygons for ring in polygon]
        xs = [x for ring in rings for x, _ in ring]
        ys = [y for ring in rings for _, y in ring]
        props = feature["properties"]
        areas[int(props["area_numbe"])] = {
            "name": props["community"].title(),
            "bbox": (min(xs), min(ys), max(xs), max(ys)),
            "rings": rings,
        }
    return areas


def point_in_ring(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    """Ray casting: count crossings of a ray from (x, y) towards +x with the ring's edges; odd = inside."""
    inside = False
    xj, yj = ring[-1]
    for xi, yi in ring:
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        xj, yj = xi, yi
    return inside


def area_contains(area: dict, x: float, y: float) -> bool:
    """Inside a (multi)polygon with holes = inside an odd number of its rings."""
    min_x, min_y, max_x, max_y = area["bbox"]
    if not (min_x <= x <= max_x and min_y <= y <= max_y):
        return False
    return sum(point_in_ring(x, y, ring) for ring in area["rings"]) % 2 == 1


def find_area(areas: dict[int, dict], x: float, y: float, hint: int | None = None) -> int | None:
    """Number of the community area containing (lon, lat), trying `hint` first; None if outside the city."""
    if hint in areas and area_contains(areas[hint], x, y):
        return hint
    for number, area in areas.items():
        if number != hint and area_contains(area, x, y):
            return number
    return None
