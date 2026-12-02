"""Task 1: download Chicago incident reports for 2022-2024, then clean, classify and summarise them with Spark.

Run from the project root:  python -m src.task1_incidents

Ingest: estimate where 31 Dec 2024 sits in the newest-first listing from the average time between
the newest reports, search for its exact offset, then page with $offset/$limit until 1 Jan 2022.
Every page is cached under data/cache/socrata/crimes/ and every offset-search request under
data/cache/socrata/probes/, each with its retrieval time.

Outputs: outputs/neighbourhood_month.parquet (one row per neighbourhood, year and month) and
outputs/t1_summary.txt (cleaning row counts, neighbourhoods, date range, category mapping).
"""

import datetime as dt
import gzip
import hashlib
import json
import os
import sys
import time

import requests
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.config import (
    CACHE_DIR,
    COMMUNITY_AREAS,
    END_YEAR,
    INCIDENT_TABLE,
    OFFENCE_CATEGORIES,
    OUTPUT_DIR,
    PROCESSED_DIR,
    RAW_DIR,
    SOCRATA_APP_TOKEN,
    SOCRATA_URL,
    START_YEAR,
)
from src.utils import geo

BOUNDARIES_URL = "https://data.cityofchicago.org/resource/igwz-8jzy.geojson"
RAW_INCIDENTS = RAW_DIR / "crimes_2022_2024.parquet"
CLEAN_INCIDENTS = PROCESSED_DIR / "crimes_clean.parquet"
PAGES_CACHE = CACHE_DIR / "socrata" / "crimes"
PROBES_CACHE = CACHE_DIR / "socrata" / "probes"
T1_SUMMARY = OUTPUT_DIR / "t1_summary.txt"
CATEGORIES = ("persons", "property", "other")

# Newest-first, with ":id" breaking ties so pages never overlap or skip rows.
ORDER = "date DESC, :id"
PAGE_SIZE = 50_000
SAMPLE_SIZE = 5_000
LOWER = dt.datetime(START_YEAR, 1, 1)  # inclusive
UPPER = dt.datetime(END_YEAR + 1, 1, 1)  # exclusive
# App token is optional (SODA 2 needs no auth); when set it only lifts the anonymous throttling limit.
HEADERS = {"X-App-Token": SOCRATA_APP_TOKEN} if SOCRATA_APP_TOKEN else {}

_last_call = 0.0


def get_spark() -> SparkSession:
    # Python workers default to whatever `python3` is on PATH (e.g. macOS's 3.9); use this interpreter.
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    return SparkSession.builder.appName("SafeStay").master("local[*]").getOrCreate()


def soda_get(url: str, params: dict):
    """One Socrata request, at least 1 s after the previous one. Returns (JSON, retrieved_at UTC ISO)."""
    global _last_call
    wait = 1.0 - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    resp = requests.get(url, params=params, headers=HEADERS, timeout=600)
    _last_call = time.monotonic()
    resp.raise_for_status()
    return resp.json(), dt.datetime.now(dt.timezone.utc).isoformat()


def soda_cached(url: str, params: dict):
    """soda_get, answered from PROBES_CACHE when this exact request was saved before. Returns (JSON, retrieved_at)."""
    request = {"url": url, "params": params}
    path = PROBES_CACHE / f"{hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()}.json"
    if path.exists():
        entry = json.loads(path.read_text())
        return entry["payload"], entry["retrieved_at"]
    payload, retrieved_at = soda_get(url, params)
    PROBES_CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**request, "payload": payload, "retrieved_at": retrieved_at}))
    return payload, retrieved_at


def date_at(offset: int) -> dt.datetime:
    rows, _ = soda_cached(SOCRATA_URL, {"$select": "date", "$order": ORDER, "$limit": 1, "$offset": offset})
    return dt.datetime.fromisoformat(rows[0]["date"])


def find_first_offset() -> int:
    """Smallest offset (newest-first) whose report is dated before UPPER."""
    sample, _ = soda_cached(SOCRATA_URL, {"$select": "date", "$order": ORDER, "$limit": SAMPLE_SIZE})
    newest = dt.datetime.fromisoformat(sample[0]["date"])
    oldest = dt.datetime.fromisoformat(sample[-1]["date"])
    delta = (newest - oldest) / len(sample)  # average time between reports
    estimate = int((newest - UPPER) / delta)

    # Gallop from the estimate until the boundary is bracketed (lo: not before UPPER, hi: before), then bisect.
    if date_at(estimate) < UPPER:
        hi, step = estimate, 1024
        lo = hi - step
        while lo > 0 and date_at(lo) < UPPER:
            hi, step = lo, step * 2
            lo = hi - step
        lo = lo if lo > 0 else -1
    else:
        lo, step = estimate, 1024
        hi = lo + step
        while date_at(hi) >= UPPER:
            lo, step = hi, step * 2
            hi = lo + step
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if date_at(mid) < UPPER:
            hi = mid
        else:
            lo = mid
    print(f"estimated offset {estimate:,} -> exact {hi:,}")
    return hi


def download_pages(first_offset: int):
    """Page newest -> oldest from first_offset until a page ends before LOWER; reuses cached pages."""
    pages_dir = PAGES_CACHE / f"from_offset_{first_offset}"
    pages_dir.mkdir(parents=True, exist_ok=True)
    offset, page = first_offset, 0
    while True:
        path = pages_dir / f"page_{page:03d}.jsonl.gz"
        meta_path = pages_dir / f"page_{page:03d}.meta.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text())
            source = "cached"
        else:
            rows, retrieved_at = soda_get(SOCRATA_URL, {"$order": ORDER, "$limit": PAGE_SIZE, "$offset": offset})
            with gzip.open(path, "wt") as f:
                for row in rows:
                    f.write(json.dumps(row) + "\n")
            meta = {
                "url": SOCRATA_URL, "order": ORDER, "offset": offset, "limit": PAGE_SIZE,
                "retrieved_at": retrieved_at, "n_rows": len(rows),
                "first_date": rows[0]["date"] if rows else None,
                "last_date": rows[-1]["date"] if rows else None,
            }
            meta_path.write_text(json.dumps(meta, indent=2))  # written last: marks the page complete
            source = "live"
        print(f"page {page:3d} offset {offset:>9,} {source:6} {meta['n_rows']:>6,} rows  "
              f"{meta['first_date']} .. {meta['last_date']}")
        if meta["n_rows"] < PAGE_SIZE or dt.datetime.fromisoformat(meta["last_date"]) < LOWER:
            return pages_dir
        offset += PAGE_SIZE
        page += 1


def ingest(spark: SparkSession, force: bool = False) -> DataFrame:
    """Raw reports dated [LOWER, UPPER), saved as Parquet. Reuses the saved Parquet unless `force`."""
    if force or not RAW_INCIDENTS.exists():
        pages_dir = download_pages(find_first_offset())
        # ISO date strings sort chronologically, so string comparison trims the edge pages exactly.
        (spark.read.json(str(pages_dir / "*.jsonl.gz"))
            .filter((F.col("date") >= LOWER.isoformat()) & (F.col("date") < UPPER.isoformat()))
            .write.mode("overwrite").parquet(str(RAW_INCIDENTS)))
    return spark.read.parquet(str(RAW_INCIDENTS))


def ensure_community_areas() -> None:
    """Download the community-area boundaries once, recording when they were retrieved."""
    if COMMUNITY_AREAS.exists():
        return
    geojson, retrieved_at = soda_get(BOUNDARIES_URL, {"$limit": 1000})
    geojson["retrieved_at"] = retrieved_at
    COMMUNITY_AREAS.write_text(json.dumps(geojson))


def clean(spark: SparkSession, raw: DataFrame) -> tuple[DataFrame, list[dict]]:
    """Cleaning steps, each with the number of rows it removed. Saves and returns the cleaned rows.

    - Duplicates: same report `id`. Shared case numbers are kept: they are homicides, which Chicago
      records one row per victim, so they are separate victims rather than repeated reports.
    - Date: missing or not parseable as a timestamp.
    - Neighbourhood: `community_area` missing or not one of the city's 77 areas (the API uses 0 for unknown).
    - Coordinates: latitude/longitude missing, unparseable or 0.
    - Inside the city: the point must fall inside one of the 77 community-area polygons (ray casting).
    """
    ensure_community_areas()
    areas = geo.load_community_areas()
    in_area = F.udf(lambda lon, lat, hint: geo.find_area(areas, lon, lat, hint), "int")

    stages = [("Raw rows, 2022-01-01 to 2024-12-31", raw)]
    stages.append(("Duplicate reports (same id)", stages[-1][1].dropDuplicates(["id"])))
    stages.append(("No valid date", stages[-1][1].filter(F.try_to_timestamp(F.col("date")).isNotNull())))
    stages.append(("No neighbourhood (community_area missing or not 1-77)", stages[-1][1]
        .withColumn("community_area", F.expr("try_cast(community_area AS INT)"))
        .filter(F.col("community_area").between(1, 77))))
    stages.append(("No valid coordinates (missing or 0)", stages[-1][1]
        .withColumn("latitude", F.expr("try_cast(latitude AS DOUBLE)"))
        .withColumn("longitude", F.expr("try_cast(longitude AS DOUBLE)"))
        .filter(F.col("latitude").isNotNull() & F.col("longitude").isNotNull()
                & (F.col("latitude") != 0) & (F.col("longitude") != 0))))
    stages.append(("Outside the city (in no community-area polygon)", stages[-1][1]
        .filter(in_area("longitude", "latitude", "community_area").isNotNull())))

    stages[-1][1].write.mode("overwrite").parquet(str(CLEAN_INCIDENTS))
    cleaned = spark.read.parquet(str(CLEAN_INCIDENTS))

    counts = [df.count() for _, df in stages[:-1]] + [cleaned.count()]
    steps = [
        {"step": name, "removed": None if i == 0 else counts[i - 1] - counts[i], "remaining": counts[i]}
        for i, (name, _) in enumerate(stages)
    ]
    return cleaned, steps


def classify(cleaned: DataFrame) -> DataFrame:
    """Add `category` (persons, property or other) from `primary_type` via OFFENCE_CATEGORIES.

    The dict becomes a Spark map literal, so the lookup runs inside Spark; unlisted types become "other".
    """
    lookup = F.create_map(*[F.lit(x) for pair in OFFENCE_CATEGORIES.items() for x in pair])
    return cleaned.withColumn("category", F.coalesce(lookup[F.col("primary_type")], F.lit("other")))


def summarise(spark: SparkSession, classified: DataFrame) -> DataFrame:
    """One row per neighbourhood, year and month, saved as INCIDENT_TABLE and returned.

    Columns: community_area, neighbourhood, year, month, incidents, persons, property, other,
    top_offence_1..3 (most common `primary_type`, ties broken alphabetically; null if fewer types).
    Every neighbourhood gets all 36 months: a month without incidents is a row of zeros, not a missing row.
    """
    keys = ["community_area", "year", "month"]
    incidents = classified.withColumn("ts", F.to_timestamp("date")).select(
        "community_area", F.year("ts").alias("year"), F.month("ts").alias("month"), "category", "primary_type")

    counts = incidents.groupBy(keys).agg(
        F.count("*").alias("incidents"),
        *[F.count_if(F.col("category") == c).alias(c) for c in CATEGORIES],
    )
    rank = Window.partitionBy(keys).orderBy(F.desc("count"), "primary_type")
    top = (
        incidents.groupBy(*keys, "primary_type").count()
        .withColumn("rank", F.row_number().over(rank))
        .filter(F.col("rank") <= 3)
        .groupBy(keys).pivot("rank", [1, 2, 3]).agg(F.first("primary_type"))
        .withColumnsRenamed({str(i): f"top_offence_{i}" for i in (1, 2, 3)})
    )

    areas = geo.load_community_areas()
    names = spark.createDataFrame(
        [(n, a["name"]) for n, a in sorted(areas.items())], "community_area int, neighbourhood string")
    months = spark.createDataFrame(
        [(y, m) for y in range(START_YEAR, END_YEAR + 1) for m in range(1, 13)], "year int, month int")
    table = (
        names.crossJoin(months)
        .join(counts, keys, "left")
        .join(top, keys, "left")
        .fillna(0, subset=["incidents", *CATEGORIES])
        .select("community_area", "neighbourhood", "year", "month", "incidents", *CATEGORIES,
                *[f"top_offence_{i}" for i in (1, 2, 3)])
        .orderBy(keys)
    )
    table.coalesce(1).write.mode("overwrite").parquet(str(INCIDENT_TABLE))
    return spark.read.parquet(str(INCIDENT_TABLE))


def summary(cleaned: DataFrame, steps: list[dict], table: DataFrame) -> str:
    """Row counts before and after each cleaning step, number of neighbourhoods, date range, category
    mapping, and the size of the neighbourhood-month table."""
    date_range = cleaned.agg(F.min("date").alias("lo"), F.max("date").alias("hi")).first()
    n_areas = cleaned.select("community_area").distinct().count()
    lines = ["Task 1 - Chicago incident data (data.cityofchicago.org, dataset ijzp-q8t2)", "", "Cleaning steps:"]
    for s in steps:
        removed = "" if s["removed"] is None else f"removed {s['removed']:>7,}  "
        lines.append(f"  {s['step']:<55} {removed}rows {s['remaining']:>9,}")
    lines += [
        "",
        f"Rows before cleaning: {steps[0]['remaining']:,}",
        f"Rows after cleaning:  {steps[-1]['remaining']:,} ({steps[0]['remaining'] - steps[-1]['remaining']:,} removed)",
        f"Neighbourhoods (community areas): {n_areas}",
        f"Date range: {date_range.lo} to {date_range.hi}",
        "",
        "Category mapping (primary_type -> category, rows):",
    ]
    mapping = cleaned.groupBy("category", "primary_type").count().orderBy("category", F.desc("count")).collect()
    lines += [f"  {r.primary_type:<35} {r.category:<9} {r['count']:>9,}" for r in mapping]
    totals = cleaned.groupBy("category").count().orderBy("category").collect()
    lines += ["", "Rows per category:"] + [f"  {r.category:<9} {r['count']:>9,}" for r in totals]
    shape = table.agg(
        F.count("*").alias("rows"),
        F.countDistinct("community_area").alias("areas"),
        F.countDistinct("year", "month").alias("months"),
        F.sum("incidents").alias("incidents"),
        F.count_if(F.col("incidents") == 0).alias("empty"),
    ).first()
    lines += [
        "",
        f"{INCIDENT_TABLE.name}: {shape.rows:,} rows ({shape.areas} neighbourhoods x {shape.months} months), "
        f"{shape.incidents:,} incidents, {shape.empty} neighbourhood-months with no incidents",
    ]
    return "\n".join(lines)


def main() -> None:
    spark = get_spark()
    cleaned, steps = clean(spark, ingest(spark))
    cleaned = classify(cleaned)
    table = summarise(spark, cleaned)
    text = summary(cleaned, steps, table)
    T1_SUMMARY.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
