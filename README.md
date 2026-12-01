# CS4371 SafeStay (Chicago): developer README

> **WIP.** Developer notes and progress tracking for the team. Not the README we submit; the final one
> must explain installing, setting environment variables, and running each task and the assistant
> (spec, ground rules). Assignment: `Group_Project_2_CS4371.md`. Report draft: `REPORT.md`.

## Progress

| Task | Marks | Owner | Module | Status | Outputs |
| --- | --- | --- | --- | --- | --- |
| 1 Incident pipeline (Spark) | 18 | Julian | `src/task1_incidents.py` | ✅ Done | `neighbourhood_month.parquet`, `t1_summary.txt` |
| 2 Monthly outlook | 18 | Julian | `src/task2_outlook.py` | ✅ Done (uncommitted) | `t2_outlook_{january,july}.csv`, `t2_summary_{january,july}.md` |
| 3 LLM crime levels vs data | 18 | | `src/task3_llm_evaluation.py` | ⬜ Not started (empty file) | `t3_llm_answers.json`, `t3_comparison.csv`, `t3_metrics.txt` |
| 4 Hotel search | 24 | | `src/task4_hotels.py` | ✅ Core logic and required CSV exports complete; cached-price fallback included | `t4_hotels.csv` (56 hotels; 52 priced), `t4_nearby.csv` (37 alternatives for 2 hotels) |
| 5 Assistant + web app | 20 | Everyone | `src/task5_assistant.py`, `app.py` | 🟡 Built; waits on T6, T8 | `t5_transcripts.md` (≥ 5 conversations) |
| 6 Best month | 8 | | `src/task6_best_months.py` | ⬜ Not started (empty file) | `t6_best_months.csv` |
| 7 Evaluation | 12 | | `src/task7_evaluation.py` | ⬜ Not started (empty file); needs T5 done | `t7_evaluation.csv` |
| 8 Attractions + neighbourhoods | 22 | | `src/task8_attractions.py` | ⬜ Not started (empty file) | `t8_attractions_<month>.csv`, `t8_neighbourhoods_<month>.csv`, `t8_summary_<month>.md` (≥ 2 months) |
| Report + responsible use | 30 + 10 | | `REPORT.md` | 🟡 Outline only | PDF, 10–15 pages |
| AI use disclosure | required | | — | ⬜ | Report appendix + `ai_transcripts/<Member>-<Tool>-<NN>.pdf` |
| Live demo | 20 | | — | ⬜ Book a slot | — |

### Open items

- [ ] T3: Gemini Flash or Ollama as the second model (`GEMINI_API_KEY` / `OLLAMA_BASE_URL` are in config).
- [ ] T8: use haversine from `src/utils/geo.py` for hotels within 1 km.
- [ ] T6: choose and justify the scoring rule (goes in the report).
- [ ] T7: ≥ 20 hand-labelled requests (Appendix B + ours); measure field accuracy, number-check pass rate,
      follow-up/decline accuracy, time and API calls per request.
- [ ] T8: attraction and neighbourhood scoring rules (go in the report).
- [ ] T5: record `t5_transcripts.md`, incl. one missing-field and one out-of-scope conversation.
- [ ] Final README (install, env vars, run each task and the app).
- [ ] Submission ZIP `<GroupNumber>-Chicago-GP2.zip`: code, README, cache (if < 200 MB), all outputs, report PDF,
      `ai_transcripts/`. No keys, no full raw incident data.

## Setup

Python ≥ 3.13 and a Java runtime for PySpark.

```sh
uv sync                              # or: pip install -r requirements.txt
cp .env.example .env                 # then fill in the keys
```

`.env` (read by `src/config.py`; never commit it):

| Variable | Needed for |
| --- | --- |
| `GROQ_API_KEY` | T2, T3, T5, T8 (main LLM). Cached Groq replies are reused without it. |
| `GROQ_MODEL` | Defaults to `openai/gpt-oss-120b` (required by the spec). |
| `GEMINI_API_KEY` or `OLLAMA_BASE_URL` | T3 second model. |
| `SOCRATA_APP_TOKEN` | Optional; avoids throttling on the T1 download. |

## Running

Run from the project root as modules. **Run Task 1 first**: `data/`, `data/processed/` and
`outputs/*.parquet` are gitignored, and `src/task2_outlook.py` reads `outputs/neighbourhood_month.parquet`
at import time, so T2 and `app.py` (which imports T2 directly) fail without it.

```sh
python -m src.task1_incidents        # download 2022–2024 incidents (cached), clean, classify, summarise
python -m src.task2_outlook 1 7      # month numbers, default 1 7
python -m src.task4_hotels 12 --max-price 200  # full hotel inventory + nearby examples
streamlit run app.py                 # http://localhost:8501
```

- T1 downloads into `data/raw/` unless already there and caches every Socrata page under
  `data/cache/socrata/crimes/`.
- T2 writes the 15-row list and the LLM summary per month; the summary is kept only if it passes the number check.
- T4 writes all retrieved hotels to `outputs/t4_hotels.csv` and nearby
  alternatives for two automatically selected hotels to `outputs/t4_nearby.csv`.
  Per-site offers are stored as JSON in the `site_prices` CSV column.
  Run T1 first so the monthly Task 2 top-five areas are available.
- The app has two pages: **Chat** (T5 assistant) and **Plan your trip** (month picker with T6 best months
  starred, budget, map of T2 incidents + T4 hotels + T8 attractions, tables). Clicking a row in a Neighbourhoods
  table outlines that area in purple and zooms the map to it; clearing the row zooms back out. Parts whose task
  module does not exist yet show "not available yet". `.streamlit/config.toml` sets `runOnSave`.

## Layout

| Path | Contents |
| --- | --- |
| `src/config.py` | Paths, API URLs, keys from `.env`, city/years, T1 offence → category mapping |
| `src/utils/geo.py` | Community-area GeoJSON loader, hand-written ray-casting point-in-polygon (`find_area`) |
| `src/utils/llm.py` | Groq `chat()` (temperature 0, ≥ 1 s between calls, cached in `data/cache/groq/`), `grounded_chat()` (number check + one retry) |
| `src/utils/validation.py` | `unsupported_numbers()`: the number check shared by T2, T5, T8 |
| `src/taskN_*.py` | One module per task, each runnable with `python -m` |
| `app.py` | Streamlit web app (T5) |
| `data/raw/` | Raw incidents Parquet (gitignored) |
| `data/reference/` | `city_temperature.csv` (T6), `community_areas.geojson` |
| `data/cache/` | API responses: `socrata/`, `boundaries/`, `groq/` (gitignored) |
| `data/processed/` | `crimes_clean.parquet` (gitignored) |
| `outputs/` | Task deliverables |
| `task1.py` | Early marimo exploration notebook; not part of the pipeline |

## Interfaces T5 and the app call

T5 and `app.py` load these lazily via `task5_assistant.task_function()`; the authoritative list is the
docstring at the top of `src/task5_assistant.py`. Implement them with these exact names and signatures.

| Function | Returns |
| --- | --- |
| `task2_outlook.get_lists(month)` | ✅ 15 rows (5 most, 5 largest seasonal increase, 5 fewest) with persons/property split |
| `task4_hotels.search(check_in, nights, guests, max_price)` | DataFrame: hotels within budget, cheapest first; marks `is_cheapest_in_budget`, `is_cheapest_outside_top5`, and `in_top5_incident_areas` using Task 2's top-five most-reported neighbourhoods for the check-in month. Includes `hotel_key`, per-site prices, cheapest site, stay total, `price_source`, `retrieved_at`, and nullable `price_warning`. |
| `task4_hotels.get_hotel_inventory(check_in, nights, guests)` | DataFrame: complete inventory before budget filtering; includes `hotel_key`, coordinates, neighbourhood, per-site `site_prices`, `cheapest_site`, nightly `cheapest_price`, `stay_total`, `price_source`, `retrieved_at`, and nullable `price_warning`. Hotels with no rates remain present. |
| `task4_hotels.find_nearby_hotels(hotels, selected_hotel_key)` | DataFrame: every other hotel with a price within 2 km of the selected hotel, including `distance_km`, sorted cheapest first; requires the full unfiltered inventory |
| `task4_hotels.load_hotels(month)` | DataFrame: all hotels priced for the configured reference stay in that month (tomorrow if it remains in the current month; otherwise the first day of its next occurrence); includes per-site prices, cheapest price, `price_source`, `retrieved_at`, and nullable `price_warning` |
| `task6_best_months.best_months()` | DataFrame, one row per month: `month` (1–12), `avg_temp_f`, `avg_incidents`, `score` (higher = better), `rank` (1 = best) |
| `task8_attractions.recommend(month, max_price)` | `(top10_attractions, top5_neighbourhoods)`; any hotel prices shown include their source and retrieval time |
| `task8_attractions.summarise(month, attractions, neighbourhoods)` | Number-checked summary string, or `None` |

Hotel tables include `price_source` (`live` or `cached`) and `retrieved_at` (ISO-8601 with time zone) on each hotel row. `price_warning` is `None` normally and contains a notice when a failed API refresh used cached data. The UI derives and displays each price's age. Map reference prices use tomorrow when the selected month is the current month and tomorrow is still within it; otherwise they use the first day of the selected month's next occurrence. The 3-night and 2-guest defaults are configured in `src/config.py`; this reference stay is shown separately from a traveler's actual trip dates.

## Conventions (from the spec's ground rules)

- **No frameworks** beyond `requests`, PySpark, pandas (small final tables), the Groq/Gemini SDK or plain HTTP,
  Streamlit. No LangChain/LlamaIndex/etc.
- **Cache every API response** on disk with its retrieval time and reuse it; wait ≥ 1 s between calls to the
  same service. There is no shared `cache.py`: follow the pattern in `task1_incidents.py` / `utils/llm.py`.
- **Every number shown has a source** (processed data or an API response). LLM-only numbers are labelled as
  LLM estimates. Prices show when they were retrieved (live or cached, with age).
- **LLM text** goes through `grounded_chat()` (or `unsupported_numbers()`) before it is shown.
- **Wording:** "reported incidents", never "safe"/"dangerous" neighbourhoods. No demographic fields.
- **Hotels:** search and compare only; no bookings or payment details.
- Neighbourhood = Chicago community area (77), keyed by `community_area`, named via `neighbourhood`.
