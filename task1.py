import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    import requests


    return mo, requests


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## Data Ingest
    Source: https://data.cityofchicago.org/resource/ijzp-q8t2.json

    Interestingly, if we use SODA2 to query the api, we do not need an authentication token.
    """)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    We also can get the boundaries from this dataset: https://data.cityofchicago.org/resource/igwz-8jzy.json
    """)


@app.cell
def _(requests):
    SOURCE_DATA = 'https://data.cityofchicago.org/resource/crimes.json' # alternatively can request in csv format.
    BOUNDARIES_DATA = 'https://data.cityofchicago.org/resource/igwz-8jzy.json'

    r = requests.get(SOURCE_DATA, params={"$limit":"5000"})
    data=r.json()
    return BOUNDARIES_DATA, SOURCE_DATA, data


@app.cell
def _(data):
    from pyspark.sql import SparkSession

    spark = (
        SparkSession.builder
        .appName("ChicagoCrimeNames")
        .master("local[*]")
        .getOrCreate()
    )

    df = spark.createDataFrame(data)

    df.show(5)
    df.printSchema()
    return df, spark


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    We can turn these into epoch timestamps and then use ordering
    """)


@app.cell
def _(df):
    from pyspark.sql import functions as F
    import datetime as dt

    start = dt.date(2022,1,1)
    stop = dt.date(2024,12,31)

    # search for the [stop] date

    max = df.select(F.max('date')).first()[0]
    max = dt.datetime.fromisoformat(max)
    min = df.select(F.min('date')).first()[0]
    min = dt.datetime.fromisoformat(min)

    delta=(max-min)/5000
    return F, delta, dt, start, stop


@app.cell
def _(delta, start, stop):
    (stop-start)/delta


@app.cell
def _(SOURCE_DATA, delta, dt, requests, start, stop):
    import os, json, gzip, time, pathlib

    # Same newest-first order as the first sample; ":id" breaks ties so pages never overlap or skip rows.
    ORDER = "date DESC, :id"
    PAGE_SIZE = 50_000
    HEADERS = {"X-App-Token": os.environ["SOCRATA_APP_TOKEN"]} if os.environ.get("SOCRATA_APP_TOKEN") else {}
    lower = dt.datetime.combine(start, dt.time())                       # 2022-01-01 00:00 (inclusive)
    upper = dt.datetime.combine(stop + dt.timedelta(days=1), dt.time())  # 2025-01-01 00:00 (exclusive)

    def soda_get(params):
        """One SODA request, at least 1 s after the previous one. Returns (rows, retrieved_at UTC ISO)."""
        _wait = 1.0 - (time.monotonic() - soda_get.last_call)
        if _wait > 0:
            time.sleep(_wait)
        _resp = requests.get(SOURCE_DATA, params=params, headers=HEADERS, timeout=600)
        soda_get.last_call = time.monotonic()
        _resp.raise_for_status()
        return _resp.json(), dt.datetime.now(dt.timezone.utc).isoformat()
    soda_get.last_call = 0.0

    def date_at(offset):
        _rows, _ = soda_get({"$select": "date", "$order": ORDER, "$limit": 1, "$offset": offset})
        return dt.datetime.fromisoformat(_rows[0]["date"])

    # search for the [stop] date: first_offset = smallest offset whose date is before `upper`.
    # Start from the delta-based estimate, gallop to bracket it, then bisect.
    _newest = date_at(0)
    estimate = int((_newest - upper) / delta)
    if date_at(estimate) < upper:
        _hi, _step = estimate, 1024
        _lo = _hi - _step
        while _lo > 0 and date_at(_lo) < upper:
            _hi, _step = _lo, _step * 2
            _lo = _hi - _step
        _lo = _lo if _lo > 0 else -1
    else:
        _lo, _step = estimate, 1024
        _hi = _lo + _step
        while date_at(_hi) >= upper:
            _lo, _step = _hi, _step * 2
            _hi = _lo + _step
    while _hi - _lo > 1:
        _mid = (_lo + _hi) // 2
        if date_at(_mid) < upper:
            _hi = _mid
        else:
            _lo = _mid
    first_offset = _hi
    print(f"estimate {estimate:,} -> exact first offset {first_offset:,} ({date_at(first_offset)})")
    return (
        HEADERS,
        ORDER,
        PAGE_SIZE,
        first_offset,
        gzip,
        json,
        lower,
        pathlib,
        soda_get,
        upper,
    )


@app.cell(hide_code=True)
def _(
    ORDER,
    PAGE_SIZE,
    SOURCE_DATA,
    dt,
    first_offset,
    gzip,
    json,
    lower,
    pathlib,
    soda_get,
):
    # Page newest -> oldest from first_offset until a page ends before `lower`.
    # Each page is cached as gzipped JSON lines plus a .meta.json with its retrieval time; reruns reuse it.
    pages_dir = pathlib.Path("data/cache/socrata/crimes") / f"from_offset_{first_offset}"
    pages_dir.mkdir(parents=True, exist_ok=True)
    _offset, _page = first_offset, 0
    while True:
        _path = pages_dir / f"page_{_page:03d}.jsonl.gz"
        _meta = pages_dir / f"page_{_page:03d}.meta.json"
        if _meta.exists():
            _info = json.loads(_meta.read_text())
            _src = "cached"
        else:
            _rows, _retrieved = soda_get({"$order": ORDER, "$limit": PAGE_SIZE, "$offset": _offset})
            with gzip.open(_path, "wt") as _f:
                for _row in _rows:
                    _f.write(json.dumps(_row) + "\n")
            _info = {
                "url": SOURCE_DATA, "order": ORDER, "offset": _offset, "limit": PAGE_SIZE,
                "retrieved_at": _retrieved, "n_rows": len(_rows),
                "first_date": _rows[0]["date"] if _rows else None,
                "last_date": _rows[-1]["date"] if _rows else None,
            }
            _meta.write_text(json.dumps(_info, indent=2))
            _src = "live"
        print(f"page {_page:3d} offset {_offset:>9,} {_src:6} {_info['n_rows']:>6,} rows  {_info['first_date']} .. {_info['last_date']}")
        if _info["n_rows"] < PAGE_SIZE or dt.datetime.fromisoformat(_info["last_date"]) < lower:
            break
        _offset += PAGE_SIZE
        _page += 1
    return (pages_dir,)


@app.cell(hide_code=True)
def _(F, lower, mo, pages_dir, spark, upper):
    # Trim the edge pages to [lower, upper) and save the raw rows as Parquet with Spark.
    # ISO date strings sort chronologically, so plain string comparison is exact.
    RAW_PARQUET = "data/raw/crimes_2022_2024.parquet"
    _raw = spark.read.json(str(pages_dir / "*.jsonl.gz"))
    _in_range = _raw.filter((F.col("date") >= lower.isoformat()) & (F.col("date") < upper.isoformat()))
    _in_range.write.mode("overwrite").parquet(RAW_PARQUET)

    crimes_raw = spark.read.parquet(RAW_PARQUET)
    _n = crimes_raw.count()
    _n_ids = crimes_raw.select("id").distinct().count()
    _range = crimes_raw.agg(F.min("date").alias("lo"), F.max("date").alias("hi")).first()
    mo.md(f"""
    Saved **{_n:,}** rows to `{RAW_PARQUET}` ({_n - _n_ids:,} repeated ids), dates {_range.lo} .. {_range.hi}.
    """)
    return (crimes_raw,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## Data Cleaning
    Using Spark, remove duplicate observations, and rows that are missing a date, or do not have valid coordinates/neighborhood.
    """)


@app.cell
def _(BOUNDARIES_DATA, HEADERS, dt, json, mo, pathlib, requests):
    # Community-area boundaries (the city's 77 neighbourhoods), cached on disk with their retrieval time.
    BOUNDARIES_CACHE = pathlib.Path("data/cache/boundaries/community_areas.json")
    if BOUNDARIES_CACHE.exists():
        _cached = json.loads(BOUNDARIES_CACHE.read_text())
    else:
        _resp = requests.get(BOUNDARIES_DATA, params={"$limit": 1000}, headers=HEADERS, timeout=120)
        _resp.raise_for_status()
        _cached = {"url": BOUNDARIES_DATA, "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(), "rows": _resp.json()}
        BOUNDARIES_CACHE.parent.mkdir(parents=True, exist_ok=True)
        BOUNDARIES_CACHE.write_text(json.dumps(_cached))

    # area number -> name, bounding box and every ring (outer boundaries and holes) as (lon, lat) tuples.
    # (Bounding box via sorted(): the `max`/`min` variables in the delta cell shadow the builtins.)
    community_areas = {}
    for _feat in _cached["rows"]:
        _rings = [[(float(_x), float(_y)) for _x, _y in _ring] for _poly in _feat["the_geom"]["coordinates"] for _ring in _poly]
        _xs = sorted(_p[0] for _ring in _rings for _p in _ring)
        _ys = sorted(_p[1] for _ring in _rings for _p in _ring)
        community_areas[int(_feat["area_numbe"])] = {
            "name": _feat["community"].title(),
            "bbox": (_xs[0], _ys[0], _xs[-1], _ys[-1]),
            "rings": _rings,
        }

    def point_in_ring(x, y, ring):
        """Ray casting: count crossings of a ray from (x, y) towards +x with the ring's edges; odd = inside."""
        _inside = False
        _xj, _yj = ring[-1]
        for _xi, _yi in ring:
            if (_yi > y) != (_yj > y) and x < (_xj - _xi) * (y - _yi) / (_yj - _yi) + _xi:
                _inside = not _inside
            _xj, _yj = _xi, _yi
        return _inside

    def area_contains(area, x, y):
        """Inside a (multi)polygon with holes = inside an odd number of its rings."""
        _minx, _miny, _maxx, _maxy = area["bbox"]
        if not (_minx <= x <= _maxx and _miny <= y <= _maxy):
            return False
        return sum(point_in_ring(x, y, _ring) for _ring in area["rings"]) % 2 == 1

    def find_area(x, y, hint=None):
        """Number of the community area containing (lon, lat), trying `hint` first; None if outside the city."""
        if hint in community_areas and area_contains(community_areas[hint], x, y):
            return hint
        for _num, _area in community_areas.items():
            if _num != hint and area_contains(_area, x, y):
                return _num
        return None

    mo.md(f"{len(community_areas)} community areas, {sum(len(_r) for _a in community_areas.values() for _r in _a['rings']):,} boundary vertices, retrieved {_cached['retrieved_at']}")
    return (find_area,)


@app.cell(hide_code=True)
def _(F, crimes_raw, find_area, mo, spark):
    # Cleaning with Spark. Each step records how many rows it removed.
    # - Duplicates: same report `id`. Shared case numbers are kept: they are homicides, which Chicago
    #   records one row per victim, so they are separate victims rather than repeated reports.
    # - Date: missing or not parseable as a timestamp.
    # - Neighbourhood: `community_area` missing or not one of the city's 77 areas (the API uses 0 for unknown).
    # - Coordinates: latitude/longitude missing, unparseable or 0.
    # - Inside the city: the point must fall inside one of the 77 community-area polygons (ray casting).
    CLEAN_PARQUET = "data/processed/crimes_clean.parquet"
    _find_area = F.udf(lambda lon, lat, hint: find_area(lon, lat, hint), "int")

    _stages = [("Raw rows, 2022-01-01 to 2024-12-31", crimes_raw)]
    _stages.append(("Duplicate reports (same id)", _stages[-1][1].dropDuplicates(["id"])))
    _stages.append(("No valid date", _stages[-1][1].filter(F.try_to_timestamp(F.col("date")).isNotNull())))
    _stages.append(("No neighbourhood (community_area missing or not 1-77)", _stages[-1][1]
        .withColumn("community_area", F.col("community_area").try_cast("int"))
        .filter(F.col("community_area").between(1, 77))))
    _stages.append(("No valid coordinates (missing or 0)", _stages[-1][1]
        .withColumn("latitude", F.col("latitude").try_cast("double"))
        .withColumn("longitude", F.col("longitude").try_cast("double"))
        .filter(F.col("latitude").isNotNull() & F.col("longitude").isNotNull()
                & (F.col("latitude") != 0) & (F.col("longitude") != 0))))
    _stages.append(("Outside the city (in no community-area polygon)", _stages[-1][1]
        .filter(_find_area("longitude", "latitude", "community_area").isNotNull())))

    _stages[-1][1].write.mode("overwrite").parquet(CLEAN_PARQUET)
    crimes_clean = spark.read.parquet(CLEAN_PARQUET)

    cleaning_steps = []
    _prev = None
    for _step, _df in _stages:
        _n = crimes_clean.count() if _df is _stages[-1][1] else _df.count()
        cleaning_steps.append({"step": _step, "removed": None if _prev is None else _prev - _n, "remaining": _n})
        _prev = _n
    mo.ui.table(cleaning_steps, selection=None, label="Task 1 cleaning")
    return cleaning_steps, crimes_clean


@app.cell(hide_code=True)
def _(F, cleaning_steps, crimes_clean):
    # Task 1 summary: row counts before and after each cleaning step, number of neighbourhoods, date range.
    _range = crimes_clean.agg(F.min("date").alias("lo"), F.max("date").alias("hi")).first()
    _n_areas = crimes_clean.select("community_area").distinct().count()
    _lines = ["Task 1 - Chicago incident data (data.cityofchicago.org, dataset ijzp-q8t2)", "", "Cleaning steps:"]
    for _s in cleaning_steps:
        _removed = "" if _s["removed"] is None else f"removed {_s['removed']:>7,}  "
        _lines.append(f"  {_s['step']:<55} {_removed}rows {_s['remaining']:>9,}")
    _lines += [
        "",
        f"Rows before cleaning: {cleaning_steps[0]['remaining']:,}",
        f"Rows after cleaning:  {cleaning_steps[-1]['remaining']:,} ({cleaning_steps[0]['remaining'] - cleaning_steps[-1]['remaining']:,} removed)",
        f"Neighbourhoods (community areas): {_n_areas}",
        f"Date range: {_range.lo} to {_range.hi}",
    ]
    print("\n".join(_lines))


if __name__ == "__main__":
    app.run()
