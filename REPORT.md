---
title: "SafeStay: An LLM-Assisted Trip Planner Built on Open City Data"
subtitle: "CS4371 Group Project 2 — Chicago"
author: "Group [NN]: [Member 1], [Member 2], [Member 3], [Member 4]"
date: "December 2026"
---

<!--
OUTLINE — fill in later, then export (e.g. `pandoc REPORT.md -o REPORT.pdf`).
Length: 10–15 pages, NOT counting Appendix A (AI use).
Rubric: Report 30 + Responsible use 10 (marked separately). Marks per section noted in each heading comment.
Rule of thumb: every number quoted must come from `outputs/` or a cached API response; prices need retrieval time.
Wording: "reported incidents", never "dangerous"/"safe" neighbourhoods.
-->

# 1. Introduction

<!-- ~0.5 page -->

- Goal of SafeStay in one paragraph: plan a stay in Chicago from incident data, hotel prices, temperature, OSM attractions, with an LLM front end.
- Assigned city (Chicago) and why the neighbourhood unit is the 77 community areas (`community_area`).
- Which LLMs were used: main `openai/gpt-oss-120b` on Groq; second model for Task 3 ([Gemini Flash / Ollama model]); whether the OpenRouter backup was ever needed.
- Roadmap of the report.

# 2. Architecture, Data Sources and Data Cleaning

<!-- 6 marks. ~1.5 pages -->

## 2.1 Architecture

- Figure: architecture diagram (data sources → cache → Spark / pandas processing → task modules → LLM → Streamlit app).
- Short walk-through of the modules in `src/` (`config.py`, `utils/` helpers, `task1`–`task8`, `app.py`).
- Caching design: one file per response with retrieval timestamp, reuse policy, ≥1 s throttling per service, fallback to cache when a service fails.
- How keys are handled (environment variables, `.env.example`, never shown in the app).

## 2.2 Data sources

| Source | What we used | Endpoint / file | Retrieved on | Terms / licence |
|---|---|---|---|---|
| Chicago Data Portal (Socrata) | Crimes 2022–2024 | `ijzp-q8t2` | [date] | [ ] |
| Chicago Data Portal (Socrata) | Community area boundaries | `igwz-8jzy` | [date] | [ ] |
| Xotelo | Hotel list and rates by site | `data.xotelo.com/api/list`, `/rates` (`g35805`) | [date range] | [ ] |
| SerpApi Google Hotels (backup) | [used? / not used] | | | |
| OpenStreetMap Overpass | Attractions | `overpass-api.de/api/interpreter` | [date] | ODbL |
| Homework 2/4 | Temperatures | `city_temperature.csv` | n/a | |
| Groq / Ollama; OpenRouter backup if used | LLM calls | chat endpoints | [date range] | [ ] |

## 2.3 Data cleaning overview

- Summary of cleaning applied to each source (incidents detailed in §3; hotels: missing coordinates / prices; attractions: unnamed features, duplicates, outside city).
- Demographic fields excluded (state which, if any, exist in the Chicago data).

# 3. Spark Processing (Task 1)

<!-- 6 marks. ~1.5 pages -->

## 3.1 Ingestion

- Paging strategy (`$limit` / `$offset`, newest-first ordering with `:id` tie-break, binary search for the first offset), page size, number of pages, cached pages, app token.
- Raw Parquet location and size.

## 3.2 Cleaning steps and row counts

| Step | Rows before | Rows removed | Rows after |
|---|---|---|---|
| Raw download (2022-01-01 to 2024-12-31) | | — | |
| Remove duplicate reports | | | |
| Remove rows without a date | | | |
| Remove rows without a community area | | | |
| Remove rows without valid coordinates | | | |
| Keep only incidents inside Chicago | | | |
| **Final** | | | |

- Number of neighbourhoods and date range (from `t1_summary.txt`).
- Notes on any judgement calls (e.g. how "inside the city" was tested, coordinate bounds).

## 3.3 Category mapping

- Rule: FBI NIBRS split into persons / property / society ("other"), with robbery → persons and criminal trespass → property; unlisted types → other.

| Category | Chicago `primary_type` values |
|---|---|
| Crimes against persons | |
| Crimes against property | |
| Other | |

## 3.4 Summary table

- Schema of `neighbourhood_month.parquet` (community area, year, month, total, per-category counts, top-3 offence types) and how the top 3 were computed (window function / ties).
- Small excerpt of the table.

# 4. Prompts and Checks

<!-- 6 marks. ~2 pages -->

## 4.1 LLM call setup

- Task 3 uses a system and user message, temperature 0, and JSON output. Groq is the primary model; if Groq is unavailable, the code tries OpenRouter’s free model router when `OPENROUTER_API_KEY` is set. The second model is Ollama. All provider responses are cached and calls to each service are spaced by at least one second.

## 4.2 Prompts

- One subsection or boxed listing per prompt (full text, or full text in an appendix with key lines here):
  - Task 2 grounded outlook summary.
  - Task 3 system prompt (both providers):
    > Return one JSON object with exactly one key, "neighbourhoods".
    > Its value is a list of objects with `name` (text), `rating` (integer 1–5), and `estimated_incidents_per_month` (a non-negative number).
    > Include each neighbourhood once. Do not add explanations or Markdown. Treat estimates as your own estimates.
  - Task 3 without-data user message: “Estimate reported incidents in Chicago. Rate each neighbourhood from 1 to 5 and estimate its average number of reported incidents per month. Return the required JSON.” It then provides `Neighbourhoods:` and the newline-separated Task 1 names, without incident figures.
  - Task 3 with-data user message: the same text and names, followed by “Here are the Task 1 average reported incidents per neighbourhood-month. Use these figures to rate and estimate each neighbourhood.” and the Task 1 CSV. The exact system and user messages and responses are saved in `outputs/t3_llm_answers.json`.
  - Task 5 request extraction (JSON fields `city`, `check_in`, `nights`, `guests`, `max_price_per_night`, `month`, `preferences`).
  - Task 5 grounded answer.
  - Task 8 grounded places / neighbourhoods summary.

## 4.3 JSON validation

- Task 3 requires exactly the `neighbourhoods` JSON list and exact fields per row; names must be non-empty, ratings integers from 1–5, and estimates finite non-negative numbers. Duplicate names or malformed JSON stop the run. Missing real neighbourhoods and invented names are retained in the comparison. Task 5 checks its required fields, types, ranges and dates before running an intent.

## 4.4 Number check

- Algorithm: extract numbers from the LLM text, normalise (commas, %, $, rounding tolerance), compare to the numbers sent; pass / retry / fall back to the table.
- Known edge cases (dates, ordinal words, derived values).

## 4.5 Task 3 conclusion

An LLM alone should not be trusted to rate Chicago community areas by reported incidents. Without supplied figures it relies on model memory, which can be incomplete or inaccurate; it may also skip or invent neighbourhoods. The system therefore treats Task 1 as the source of incident levels and uses the LLM only to explain figures supplied by the data pipeline. The measured comparison is reported in §5.2.

# 5. Results (Tasks 2–8)

<!-- 8 marks. ~4–5 pages -->

## 5.1 Task 2 — Monthly neighbourhood outlook

- Months shown: [Month A], [Month B].
- Table excerpt: top 5 by incidents, top 5 seasonal increase, 5 fewest, with persons / property split.
- One passing LLM summary; how often summaries passed the number check.

## 5.2 Task 3 — LLM crime levels vs. data

| Model | Setting | Spearman ρ | Top-5 overlap | Median % error | Skipped | Invented |
|---|---|---|---|---|---|---|
| openai/gpt-oss-120b | without data | 0.2883 | 1/5 | 85.10% | none | none |
| openai/gpt-oss-120b | with data | 0.9627 | 5/5 | 0.01% | none | none |
| Ollama/llama3.2:1b | without data | 0.1493 | 1/5 | 92.56% | Washington Park | none |
| Ollama/llama3.2:1b | with data | 0.6647 | 5/5 | 0.01% | none | none |

Supplying Task 1 averages improved rank correlation and reduced percentage error for both models. Without the data, each model placed only one of the real top five in its own top five and had high median error; Ollama also skipped Washington Park. With the data, both models placed all five real top neighbourhoods in their top five and copied the supplied averages closely. This supports using Task 1 as the source of incident levels rather than relying on model memory. The near-zero with-data errors are expected because the values were provided to the models; they do not show independent predictive accuracy.

## 5.3 Task 4 — Hotel search

- Number of hotels retrieved, check-in dates used, retrieval timestamps.
- Ray-casting neighbourhood assignment (how many hotels fell outside all polygons) and haversine distance.
- Example search: cheapest within budget, cheapest outside the Task 2 top 5; prices by site.
- Nearby alternatives for two chosen hotels (excerpt of `t4_nearby.csv`).
- Failure handling: what the user sees when Xotelo is down; cached price age labels.

## 5.4 Task 5 — Assistant and web app

- Screenshots: chat page (including a follow-up question) and map page (hotels + attractions, OSM credit).
- Session state, caching (`st.cache_data`), spinners, sources shown on screen.
- Reference to `t5_transcripts.md`; brief note on the missing-field and out-of-scope conversations.

## 5.5 Task 6 — Best month to visit

- **Scoring rule** (formula + justification for weights and the 70 °F comfort point).
- Table: month, avg temp 2020–2024, |temp − 70|, avg monthly incidents 2022–2024, score, rank.
- Top three months recommended.

## 5.6 Task 7 — Evaluation

- Test set: [N ≥ 20] requests (Appendix B adapted to Chicago + our own), hand labels written before running.

| Metric | Result |
|---|---|
| Field extraction accuracy (per field / all fields) | 98.8% overall; intent 90%, each other field 100% |
| Answers passing the number check | 7/10 (70%) |
| Correct follow-up questions | 7/7 |
| Correct declines (out of scope) | 3/3 |
| Mean / median time per request | 0.42 / 0.02 seconds |
| Mean API calls per request | 0.20 (cache-warmed rerun) |

All 20 expected actions were correct (10 answers, 7 follow-ups, 3 declines). Two out-of-city requests were classified as `out_of_scope` rather than the requested `hotels` or `places` intent, but both were correctly declined. Three hotel summaries (cases 1, 14 and 18) failed the number check after its retries, so the assistant showed the result tables without an LLM summary. The 0.42-second mean and 0.20 API calls per request are from the second run after Groq, hotel-rate and Overpass responses had been cached; a cold run was slower.

## 5.7 Task 8 — Places to visit and best neighbourhoods

- Attractions retrieved (count by type, how many with Wikipedia / Wikidata tags).
- **Attraction scoring rule** + justification; top 10 for [Month A] and [Month B].
- **Neighbourhood scoring rule** + justification; top 5 for each month.
- One grounded summary and its number-check result.

# 6. Responsible Use

<!-- 10 marks, marked separately. ~1.5 pages -->

## 6.1 Reported incidents are not risk to a visitor

- Reporting and policing bias, population / footfall denominators (e.g. the Loop), offence types irrelevant to visitors, time of day, under-reporting.

## 6.2 Labelling and stigmatising neighbourhoods

- How the outlook and the Task 8 ranking can stigmatise residents; the wording choices and design decisions made to mitigate it (no "safe/dangerous", no demographic fields, showing context).

## 6.3 Relying on LLMs for facts

- What Task 3 showed; why answers are grounded and number-checked; labelling LLM estimates.

## 6.4 Terms of use of the services we called

- Socrata / Chicago Data Portal, Xotelo, SerpApi (if used), Overpass / OSM (ODbL attribution, usage policy, User-Agent), Groq, [Gemini / Ollama], OpenRouter (if used); how we complied (caching, throttling, no payment, no bookings).

# 7. Limitations

<!-- part of 4 marks. ~0.5 page -->

- Data: incident reporting lag / reclassification, community areas as a coarse unit, 3-year window.
- Hotels: Xotelo coverage, price volatility, cached price staleness.
- LLM: extraction errors, number check false positives / negatives, free-tier rate limits.
- Evaluation: small hand-labelled test set.

# 8. Contribution Table

<!-- part of 4 marks -->

| Member | Tasks / files | Report sections | Other |
|---|---|---|---|
| [Member 1] | | | |
| [Member 2] | | | |
| [Member 3] | | | |
| [Member 4] | | | |

# References

- Chicago Data Portal — Crimes 2001 to Present (`ijzp-q8t2`); Boundaries — Community Areas (`igwz-8jzy`).
- Xotelo API documentation.
- OpenStreetMap contributors, Overpass API (ODbL).
- Groq API documentation; [Gemini / Ollama] documentation.
- FBI NIBRS offence categories (basis of the category mapping).

\newpage

# Appendix A. AI Use Disclosure

<!-- Required; not counted in the page limit. Transcripts go in `ai_transcripts/<Member>-<Tool>-<Number>.pdf`. -->

| Tool | Member | Used for (tasks, files) | What we checked or changed ourselves | Transcript file |
|---|---|---|---|---|
| Claude Code, Cursor | Julian | Used for planning, drafting, debugging and testing. Cursor autocompletions to fill in various code blocks. |  |  |

- If a member used no AI tools, say so in one sentence.
- Editor code-completion use (no chat window) described here instead of a transcript.
