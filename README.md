# SafeStay Chicago: an LLM-assisted trip planner on open city data

CS4371 Group Project 2. SafeStay helps a traveler plan a stay in Chicago. It combines three years of police
incident reports (2022–2024, processed with Spark), hotel prices from Xotelo, the Homework 2/4 temperature data,
attractions from OpenStreetMap and an LLM (`openai/gpt-oss-120b` on Groq). A Streamlit web app ties these together.
Neighbourhoods are Chicago's 77 community areas.

## Requirements

- Python 3.13 or newer
- Java 17 or newer, needed only to rerun Task 1 (PySpark)
- [Ollama](https://ollama.com), needed only to rerun Task 3 (second model)

## Installation

With [uv](https://docs.astral.sh/uv/) (recommended):

```sh
uv sync
```

Or with pip:

```sh
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Run every command below from the project root. With uv, put `uv run` in front of each one
(`uv run python -m src.task2_outlook`, `uv run streamlit run app.py`).

### API cache

The submission ZIP includes the API cache under `data/cache/`: Groq replies, Xotelo hotel lists and rates, the
Overpass attractions and the community-area boundaries. Every task reads this cache before it calls a service, so the
app and most tasks work offline. If you start from a fresh clone, copy the `data/cache/` folder from the ZIP into the
project. The raw incident download (`data/raw/`, `data/processed/`, `data/cache/socrata/`) is not included. Task 1
fetches it again if you rerun it.

## Environment variables

Copy the template and fill in the keys:

```sh
cp .env.example .env
```

`src/config.py` reads `.env` at startup. Variables already set in the shell take precedence. Never commit `.env`.

| Variable | Required | Used for |
| --- | --- | --- |
| `GROQ_API_KEY` | Yes, for new LLM requests | Main LLM in Tasks 2, 3, 5, 7 and 8 and the app. Cached replies are reused without a key. Free key at [console.groq.com](https://console.groq.com). |
| `GROQ_MODEL` | No | Defaults to `openai/gpt-oss-120b`, the model the assignment requires. |
| `OLLAMA_BASE_URL` | Task 3 only | Second model for Task 3. Defaults to `http://localhost:11434`. |
| `OLLAMA_MODEL` | Task 3 only | Defaults to `llama3.2:1b` (`ollama pull llama3.2:1b`). |
| `OPENROUTER_API_KEY` | No | Backup for Task 3 if Groq is unavailable ([openrouter.ai](https://openrouter.ai)). |
| `OPENROUTER_MODEL` | No | Defaults to `openrouter/free`. |
| `SOCRATA_APP_TOKEN` | No | Avoids throttling on the Task 1 download. |
| `GEMINI_API_KEY` | No | Not used. The second model is Ollama. |

Xotelo, Overpass and the Chicago Data Portal need no key.

## Running the web app (Task 5)

```sh
streamlit run app.py
```

The app opens at http://localhost:8501 and has two pages:

- **Chat.** Type a request in plain English, for example "I am going to Chicago for three nights in July with a
  budget of $180 a night. Which areas had more reported incidents, and what is the cheapest hotel in a calmer
  area?" The assistant extracts the trip details, asks a follow-up question when one is missing and declines other
  cities and topics. It answers from the Task 2, 4, 6 and 8 results. The answer is shown only if it passes the
  number check. The conversation is kept between messages, and **New conversation** starts over.
- **Plan your trip.** Pick a month (the Task 6 best months are starred) and a nightly budget. The map shows
  reported incidents by neighbourhood (Task 2), hotels (Task 4) and attractions (Task 8). The top 10 places and
  the top 5 neighbourhoods are listed in tables below it. Clicking a neighbourhood row outlines that area and zooms
  to it.

Every table and answer shows where its numbers come from. Hotel prices are labelled live or cached, with their
retrieval time and age. If Xotelo does not answer, the app says so and uses cached prices. Map prices are for a
reference stay (3 nights, 2 guests). It starts tomorrow if the chosen month is the current month, otherwise on the
first day of the month's next occurrence.

## Running each task

Each task is a module that runs with `python -m`. All outputs are written to `outputs/`. The committed Task 1
table (`outputs/neighbourhood_month.parquet`) lets every other task run without rerunning Task 1.

| Task | Command | Outputs |
| --- | --- | --- |
| 1 Incident pipeline (Spark) | `python -m src.task1_incidents` | `neighbourhood_month.parquet`, `t1_summary.txt` |
| 2 Monthly outlook | `python -m src.task2_outlook [MONTH ...]` | `t2_outlook_<month>.csv`, `t2_summary_<month>.md` |
| 3 LLM crime levels vs data | `python -m src.task3_llm_evaluation` | `t3_llm_answers.json`, `t3_comparison.csv`, `t3_metrics.txt` |
| 4 Hotel search | `python -m src.task4_hotels [MONTH] [--max-price 200] [--refresh]` | `t4_hotels.csv`, `t4_nearby.csv` |
| 5 Assistant transcripts | `python -m src.task5_assistant` | `t5_transcripts.md` |
| 6 Best month to visit | `python -m src.task6_best_months` | `t6_best_months.csv` |
| 7 System evaluation | `python -m src.task7_evaluation` | `t7_test_cases.csv`, `t7_evaluation.csv` |
| 8 Places and neighbourhoods | `python -m src.task8_attractions [MONTH ...] [--max-price 200] [--refresh]` | `t8_attractions_<month>.csv`, `t8_neighbourhoods_<month>.csv`, `t8_summary_<month>.md` |

`MONTH` is a month number from 1 to 12. Tasks 2 and 8 default to January and July (`1 7`). Task 4 defaults to
the current month.

- **Task 1** downloads every Chicago incident from 2022–2024 through the Socrata API, paging with `$limit` and
  `$offset`. It caches each page under `data/cache/socrata/` and saves the raw data to `data/raw/`. It then cleans,
  classifies and summarises the data with Spark. `t1_summary.txt` lists the row counts after each cleaning step.
  The offence-to-category mapping is in `src/config.py`.
- **Task 2** sends the 15 rows for each month to the LLM. It keeps the summary only if every number in it appears in
  those rows (one retry). Otherwise the table is shown alone.
- **Task 3** asks Groq and the local Ollama model for neighbourhood ratings and monthly estimates, once without
  data and once with the Task 1 averages. It then compares both against the real figures. Start Ollama first
  (`ollama serve`).
- **Task 4** retrieves the Xotelo hotel list (at least 50 hotels) and nightly prices by booking site for the
  month's reference stay. It finds each hotel's neighbourhood with ray casting and lists hotels within 2 km of two
  selected hotels (haversine distance). Without `--refresh` it reuses cached rates. With `--refresh` it calls Xotelo
  first and falls back to the cache, with a warning, if the call fails. Per-site prices are stored as JSON in the
  `site_prices` column.
- **Task 5** runs five scripted conversations through the same `respond()` function as the Chat page. They
  include one with a missing field and one out-of-scope request.
- **Task 6** scores each month as 100 × (0.7 × closeness to 70 °F + 0.3 × fewer reported incidents). Both terms
  are min-max scaled over the 12 months. It uses temperatures from 2020–2024 and incidents from 2022–2024, then
  prints the top three.
- **Task 7** runs 20 hand-labelled requests (Appendix B plus our own) through the assistant. It records whether
  the extracted fields match, whether the number check passed, whether it asked a follow-up or declined, the time
  taken and the API calls made.
- **Task 8** retrieves attractions from Overpass (cached under `data/cache/overpass/`) and adds each one's
  neighbourhood, nearby hotels and reported incidents. It ranks attractions and neighbourhoods and writes a
  number-checked summary.

Dependencies: Tasks 2, 3 and 6 read the Task 1 table. Task 8 uses the Task 2 and 4 results. Tasks 5 and 7 call
Tasks 2, 4, 6 and 8.

## Preflight checks

`./preflight` checks that the project is ready for the submission and the live demo. It needs
[gum](https://github.com/charmbracelet/gum) (`brew install gum`) and uv. With no arguments it opens a menu.

| Command | What it does |
| --- | --- |
| `./preflight check` | Runs every check below and exits 1 if one fails |
| `./preflight env` | Environment variables: set or not, with a live test request for each key |
| `./preflight data` | Reference data, Task 1 data and the API caches |
| `./preflight outputs` | Every deliverable in `outputs/`: present, valid and up to date. The number check is re-run on each summary. |
| `./preflight demo` | Packages, port 8501, live services, the Appendix B missing-field and out-of-scope requests, and every month of the Plan page with the network blocked |
| `./preflight submission` | Keys in files and git history, deliverables, cache size and ZIP contents |
| `./preflight generate [T1 T2 …]` | Rebuilds missing or stale outputs in dependency order |
| `./preflight warm [MONTH …]` | Fetches the hotel rates and LLM summaries that the demo months are missing |
| `./preflight package [GROUP]` | Builds `GroupNN-Chicago-GP2.zip` without `.env` or the raw incident data. It refuses to write the ZIP if it finds a key. |

The current month's reference stay starts tomorrow, so run `./preflight warm` again on the demo day. The checks
are in `tools/preflight.py`.

## Project layout

| Path | Contents |
| --- | --- |
| `app.py` | Streamlit web app (Task 5) |
| `src/config.py` | Paths, API URLs, keys from `.env`, city and years, Task 1 offence-to-category mapping |
| `src/task1_incidents.py` … `src/task8_attractions.py` | One module per task |
| `src/utils/geo.py` | `haversine_km()`, the community-area loader and the hand-written ray-casting point-in-polygon test (`find_area`) |
| `src/utils/hotel_dates.py` | `reference_stay(month)`: the map's reference check-in, nights and guests |
| `src/utils/llm.py` | Groq `chat()` (temperature 0, at least 1 s between calls, cached in `data/cache/groq/`) and `grounded_chat()` (number check plus one retry) |
| `src/utils/validation.py` | `unsupported_numbers()`: the number check shared by Tasks 2, 5 and 8 |
| `data/reference/` | `city_temperature.csv` (Homework 2/4) and `community_areas.geojson` |
| `data/cache/` | API responses with their retrieval times |
| `outputs/` | Task deliverables |
| `preflight`, `tools/preflight.py` | Submission and demo checks |
| `task1.py` | Early marimo notebook used to explore the data. It is not part of the pipeline. |

## Data sources and terms

| Source | Used for | Access |
| --- | --- | --- |
| City of Chicago, Crimes 2001 to Present (`ijzp-q8t2`) | Task 1 incidents | Socrata API, no key |
| City of Chicago, Community Areas (`igwz-8jzy`) | Neighbourhood names and boundaries | Socrata API, no key |
| Xotelo (`g35805`) | Hotels and prices by booking site | Free, no key |
| OpenStreetMap via the Overpass API | Attractions (© OpenStreetMap contributors, ODbL) | Free, no key |
| Groq, `openai/gpt-oss-120b` | Main LLM | Free API key |
| Ollama, `llama3.2:1b` | Task 3 second model | Runs locally |
| `city_temperature.csv` | Task 6 temperatures | Homework 2/4 file |

## Ground rules followed

- No agent or retrieval frameworks. The code uses only `requests`, PySpark, pandas, the Groq SDK and Streamlit.
- Every API response is cached on disk with its retrieval time and reused. Calls to the same service are at least
  1 s apart.
- Every number shown comes from the processed data or an API response. LLM-only estimates are labelled. Prices
  show when they were retrieved.
- The app talks about "reported incidents" and never calls an area safe or dangerous. No demographic fields are
  used.
- Hotels are searched and compared only. Nothing is booked and no payment details are handled.
