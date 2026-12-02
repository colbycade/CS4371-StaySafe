# CS4371 SafeStay (Chicago): developer README

> **WIP.** Developer notes and progress tracking for the team. Not the README we submit; the final one
> must explain installing, setting environment variables, and running each task and the assistant
> (spec, ground rules). Assignment: `Group_Project_2_CS4371.md`. Report draft: `REPORT.md`.

## Progress

| Task | Marks | Owner | Module | Status | Outputs |
| --- | --- | --- | --- | --- | --- |
| 1 Incident pipeline (Spark) | 18 | Julian | `src/task1_incidents.py` | ✅ Done | `neighbourhood_month.parquet`, `t1_summary.txt` |
| 2 Monthly outlook | 18 | Julian | `src/task2_outlook.py` | ✅ Done | `t2_outlook_{january,july}.csv`, `t2_summary_{january,july}.md` |
| 3 LLM crime levels vs data | 18 | Sobbing0551 | `src/task3_llm_evaluation.py` | 🟡 Implemented; results pending model calls | `t3_llm_answers.json`, `t3_comparison.csv`, `t3_metrics.txt` |
| 4 Hotel search | 24 | Colby | `src/task4_hotels.py` | ✅ Done (56 hotels, Xotelo + cache fallback) | `t4_hotels.csv`, `t4_nearby.csv` (2 selected hotels, 37 alternatives within 2 km) |
| 5 Assistant + web app | 20 | Everyone | `src/task5_assistant.py`, `app.py` | ✅ Done (T2, T4, T6, T8 wired in) | `t5_transcripts.md` (5 conversations) |
| 6 Best month | 8 | Connor | `src/task6_best_months.py` | ✅ Done (top 3: Sep, Jun, May) | `t6_best_months.csv` |
| 7 Evaluation | 12 | Sobbing0551 | `src/task7_evaluation.py` | 🟡 20 hand-labelled requests prepared; measurements need Groq | `t7_test_cases.csv`, `t7_evaluation.csv` |
| 8 Attractions + neighbourhoods | 22 | Nitrix | `src/task8_attractions.py` | 🟡 Code present; outputs/report details pending | `t8_attractions_<month>.csv`, `t8_neighbourhoods_<month>.csv`, `t8_summary_<month>.md` (≥ 2 months) |
| Report + responsible use | 30 + 10 | | `REPORT.md` | 🟡 Outline only | PDF, 10–15 pages |
| AI use disclosure | required | | — | 🟡 Julian's raw transcripts in `transcripts/` (gitignored); not yet PDFs | Report appendix + `ai_transcripts/<Member>-<Tool>-<NN>.pdf` |
| Live demo | 20 | | — | ⬜ Book a slot | — |

### Open items

- [ ] T3: run both models and record metrics; use OpenRouter if Groq is unavailable.
- [ ] T4: fill REPORT §5.3 (hotel count, check-in dates, retrieval timestamps, what the user sees when Xotelo is
      down and cached prices are used).
- [ ] T6: write up the scoring rule in REPORT §5.5. Implemented: score = 100 × (0.7 × closeness to 70 °F +
      0.3 × fewer incidents), both min-max scaled over the 12 months; temperatures 2020–2024, incidents 2022–2024.
- [ ] T7: set `GROQ_API_KEY` and run `python -m src.task7_evaluation` to measure field accuracy, number checks, follow-up/decline accuracy, response time, and API calls.
- [ ] T8: attraction and neighbourhood scoring rules (go in the report). Use `haversine_km` from
      `src/utils/geo.py` for hotels within 1 km.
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
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | T3 second model; defaults to local Ollama with `llama3.2`. |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | Optional Groq fallback; defaults to the free `openrouter/free` router. |
| `SOCRATA_APP_TOKEN` | Optional; avoids throttling on the T1 download. |

## Running

Run from the project root as modules. `outputs/neighbourhood_month.parquet` (the T1 table) is committed, so T2, T3, T6 and `app.py` work on a fresh clone; `src/task2_outlook.py` reads it at import time. Rerun Task 1 only to rebuild it: `data/` and `data/processed/` are gitignored.

```sh
python -m src.task1_incidents        # download 2022–2024 incidents (cached), clean, classify, summarise
python -m src.task2_outlook 1 7      # month numbers, default 1 7
python -m src.task3_llm_evaluation  # Groq (OpenRouter fallback) + local Ollama
python -m src.task7_evaluation       # prepares 20 requests; measures when Groq is configured
python -m src.task6_best_months      # ranks the 12 months, prints the top 3
python -m src.task5_assistant        # records the 5 scripted chats into outputs/t5_transcripts.md
streamlit run app.py                 # http://localhost:8501
```

- T1 downloads into `data/raw/` unless already there and caches every Socrata page under
  `data/cache/socrata/crimes/` and every request of its offset search under `data/cache/socrata/probes/`.
- T2 writes the 15-row list and the LLM summary per month; the summary is kept only if it passes the number check.
- T4 (`python -m src.task4_hotels [month] [--max-price 200] [--refresh]`) writes all retrieved hotels to
  `outputs/t4_hotels.csv` and nearby alternatives for two automatically selected hotels to
  `outputs/t4_nearby.csv`. Per-site offers are stored as JSON in the `site_prices` CSV column. Xotelo responses
  are cached under `data/cache/xotelo/`; a failed refresh falls back to the cache and sets `price_warning`.
- T5 sends each scripted message through `respond()`, the function the Chat page calls, carrying the collected
  details between messages; edit `CONVERSATIONS` in `src/task5_assistant.py` to change them. The answer step gets
  the result tables without keys, coordinates and per-row retrieval times (Groq's free tier allows 8,000 tokens a
  minute). When Xotelo fails and cached prices are used, the chat answer and the Plan page say so.
- The app has two pages: **Chat** (T5 assistant) and **Plan your trip** (month picker with T6 best months
  starred, budget, map of T2 incidents + T4 hotels + T8 attractions, tables). Clicking a row in a Neighbourhoods
  table outlines that area in purple and zooms the map to it; clearing the row zooms back out. Parts whose task
  module does not exist yet show "not available yet". `.streamlit/config.toml` sets `runOnSave`.

## Preflight checks

`./preflight` checks that the project is ready for the submission and the live demo. It needs
[gum](https://github.com/charmbracelet/gum) (`brew install gum`) and uv; with no arguments it opens a menu.

| Command | What it does |
| --- | --- |
| `./preflight check` | Every check below; exits 1 if one fails |
| `./preflight env` | Environment variables the code actually reads (found by parsing `src/` and `app.py`): set or not, and a live test request per key. Lists `.env.example` drift. |
| `./preflight data` | Reference data, raw/processed T1 data and the API caches |
| `./preflight outputs` | Every deliverable in `outputs/`: present, valid (columns, row counts, cross-file consistency, the number check re-run on each summary) and up to date with the current code |
| `./preflight demo` | Packages, port 8501, uncommitted code, live services, Appendix B's missing-field and out-of-scope requests through the chat page, and every month of the Plan page with the network blocked |
| `./preflight submission` | Keys in committed files, git history, transcripts and the ZIP contents; README, report PDF, `ai_transcripts/`, deliverables, cache size |
| `./preflight generate [T1 T2 …]` | Rebuilds missing, invalid or stale outputs by running the task modules in dependency order (rebuilding T1 rebuilds everything that reads its table) |
| `./preflight warm [MONTH …]` | Fetches the hotel rates and LLM summaries the demo months are missing, through the tasks' own caching |
| `./preflight package [GROUP]` | Builds `GroupNN-Chicago-GP2.zip`: committed files, `outputs/`, the API cache, report PDF, `ai_transcripts/`. Leaves out `.env`, `data/raw/`, `data/processed/` and `data/cache/socrata/` (the raw incident data), and refuses to write the ZIP if a key is found. |

- Key and service probes are saved under `data/cache/preflight/` with their retrieval time and reused for 10
  minutes; `--fresh` probes again. `-y`/`--yes` answers yes to every question.
- The current month's reference stay starts tomorrow, so run `./preflight warm` again on the demo day.
- The checks live in `tools/preflight.py` (`uv run python -m tools.preflight <section>` prints one section as Markdown).

## Layout

| Path | Contents |
| --- | --- |
| `src/config.py` | Paths, API URLs, keys from `.env`, city/years, T1 offence → category mapping |
| `src/utils/geo.py` | `haversine_km()`, community-area GeoJSON loader, hand-written ray-casting point-in-polygon (`find_area`) |
| `src/utils/hotel_dates.py` | `reference_stay(month)`: check-in/out, nights, guests for the map's hotel price snapshot |
| `src/utils/llm.py` | Groq `chat()` (temperature 0, ≥ 1 s between calls, cached in `data/cache/groq/`), `grounded_chat()` (number check + one retry) |
| `src/utils/validation.py` | `unsupported_numbers()`: the number check shared by T2, T5, T8 |
| `src/taskN_*.py` | One module per task, each runnable with `python -m` |
| `app.py` | Streamlit web app (T5) |
| `data/raw/` | Raw incidents Parquet (gitignored) |
| `data/reference/` | `city_temperature.csv` (T6), `community_areas.geojson` |
| `data/cache/` | API responses: `socrata/`, `boundaries/`, `groq/`, `xotelo/` (gitignored) |
| `data/processed/` | `crimes_clean.parquet` (gitignored) |
| `outputs/` | Task deliverables |
| `task1.py` | Early marimo exploration notebook; not part of the pipeline |
| `preflight`, `tools/preflight.py` | Submission and demo checks (gum CLI and the Python checks behind it) |

## Interfaces T5 and the app call

T5 and `app.py` load these lazily via `task5_assistant.task_function()`; the authoritative list is the
docstring at the top of `src/task5_assistant.py`. Implement them with these exact names and signatures.

| Function | Returns |
| --- | --- |
| `task2_outlook.get_lists(month)` | ✅ 15 rows (5 most, 5 largest seasonal increase, 5 fewest) with persons/property split |
| `task4_hotels.search(check_in, nights, guests, max_price)` | ✅ DataFrame: hotels within budget, cheapest first; price per site, cheapest site, stay total, `is_cheapest_in_budget`, `is_cheapest_outside_top5`, `in_top5_incident_areas` |
| `task4_hotels.get_hotel_inventory(check_in, nights, guests)` | ✅ DataFrame: every hotel before budget filtering (hotels with no rates kept) |
| `task4_hotels.find_nearby_hotels(hotels, selected_hotel_key)` | ✅ DataFrame: priced hotels within 2 km of the selected one, with `distance_km`, cheapest first; needs the full inventory |
| `task4_hotels.load_hotels(month)` | ✅ DataFrame: all hotels priced for the month's 3-night, 2-guest reference stay; `name, lat, lon, neighbourhood, cheapest_price` |
| `task6_best_months.best_months()` | ✅ DataFrame, one row per month: `month` (1–12), `avg_temp_f`, `temp_distance_f`, `avg_incidents`, `score` (higher = better), `rank` (1 = best) |
| `task8_attractions.recommend(month, max_price)` | `(top10_attractions, top5_neighbourhoods)`; attractions need `name, lat, lon`; hotel prices carry their source and retrieval time |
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
