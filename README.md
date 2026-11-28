# CS4371-StaySafe

Starter repository for the CS4371 SafeStay project.

## Data

- `data/raw/` — downloaded Chicago police incident records for 2022–2024.
- `data/reference/` — inputs reused by the tasks: `city_temperature.csv` and
  `community_areas.geojson`.
- `data/cache/` — saved API responses from Socrata, Xotelo, and Overpass.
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