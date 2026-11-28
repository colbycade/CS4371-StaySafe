# CS4371-StaySafe

Starter repository for the CS4371 SafeStay project.

## Data

- `data/raw/` — downloaded Chicago police incident records for 2022–2024.
- `data/reference/` — inputs reused by the tasks: `city_temperature.csv` and
  `community_areas.geojson`.
- `data/cache/` — saved API responses from Socrata, Xotelo, and Overpass.
- `data/processed/` — cleaned intermediate data, e.g. Task 1's `crimes_clean.parquet`.
- `outputs/` — generated Task 1–8 deliverables.

## Source
/src contains Python scripts for each task. utils/ can be used for any shared helper code. 
Here's an idea of what we might need:
| Component | Functions / Responsibilities | Used by |
| --- | --- | --- |
| `config.py` | Paths, API keys, model names, city constants | Everyone |
| `geo.py` | Ray casting, haversine, community area lookup | T4, T8 |
| `llm.py` | Groq client, prompt execution, JSON responses | T2, T3, T5, T8 |
| `validation.py` | Number checking, structured response validation | T2, T3, T5, T7, T8 |
| `cache.py` | Save and retrieve API responses | T1, T4, T8 |

## Running
Run tasks from the project root as modules, e.g. `python -m src.task1_incidents`
(downloads 2022–2024 incidents into `data/raw/` unless already there, cleans them into
`data/processed/`, and prints the cleaning summary).

`python -m src.task2_outlook [MONTH ...]` (month numbers, default `1 7`) writes `outputs/t2_outlook_<month>.csv`
(the 15 listed neighbourhoods) and `outputs/t2_summary_<month>.md` (the LLM summary, kept only if every number in
it appears in those rows) for each month. It needs `GROQ_API_KEY` unless the summary is already cached.

Start the web app (Task 5) with `streamlit run app.py` (opens at http://localhost:8501). It needs
`GROQ_API_KEY` in `.env`. It has two pages: Chat, and Plan your trip (one month picker for Task 6's best
months, a map of Task 2 reported incidents with Task 4 hotels and Task 8 places, and their tables). The chat
and the page call the Task 2, 4, 6 and 8 functions listed at the top of `src/task5_assistant.py`; until a
task's function exists, its part says it is not available yet.