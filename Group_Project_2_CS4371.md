# CS4371
## Foundations of Big Data Management and Analytics
### Fall 2026
## Group Project 2
# SafeStay: An LLM-Assisted Trip Planner Built on Open City Data

**Deadline: December 5, 2026, 11:59 pm**

In this group project your team builds, from scratch, a system that helps a traveler plan a stay in one U.S. city. It combines a large open dataset of police incident reports (processed with Spark), live hotel prices from a free hotel API, the temperature data from Homework 2 and Homework 4, and a large language model (LLM) that turns a plain-English request into an answer, all behind a web app that runs in the browser. It also recommends places to visit using OpenStreetMap. The LLM is a central part of the system, and you will also measure how far its answers can be trusted.

A traveler should be able to ask, for example: "I am going to Chicago for three nights in July with a budget of $180 a night. Which areas had more reported incidents in July, what is the cheapest hotel in a calmer area, and what other hotels nearby fit my budget?"

## Assignment at a Glance

| Part | What you build or deliver | Marks |
|---|---|---|
| 1 | Ingest three years of police incident reports for your city and summarise them with Spark | 18 |
| 2 | Monthly neighbourhood outlook: which areas had more reported incidents in a given month | 18 |
| 3 | Crime levels from LLMs, checked against the real data | 18 |
| 4 | Hotel search: cheapest option, prices by booking site, and nearby alternatives | 24 |
| 5 | Natural-language assistant in a web app that ties Tasks 2, 4, 6 and 8 together | 20 |
| 6 | Best month to visit: temperature (Homework 2/4 data) plus incident levels | 8 |
| 7 | Evaluation of the whole system on a test set of requests | 12 |
| 8 | Places to visit and best neighbourhoods: attractions, incident levels and nearby hotels | 22 |
| | Report | 30 |
| | Responsible use (a section of the report, marked separately) | 10 |
| | Live demo to the TAs | 20 |
| | AI use disclosure with full chat transcripts | Required |
| | **Total** | **200** |

**Required:** the live demo and the AI use disclosure. A team that does not attend its live demo receives 0 for the whole project. The rules for the AI use disclosure are in their own section below.

## 0. Ground Rules

These rules apply to every task. Read them before you design anything.

- **Teams and cities.** Teams have 3 or 4 students. Each team works on the city assigned to its group number in the City Assignments sheet: Chicago, New York, San Francisco or Seattle. All four publish incident data through the same kind of API, and all four are in the Homework 2 temperature file.
- **Build it from scratch.** Write your own code for every API call, every data transformation, every prompt and every check. You may use `requests` (or `httpx`), PySpark, pandas for small final tables, an LLM provider's official Python SDK or plain HTTP, and Streamlit for the web app (its built-in map is allowed). You may not use agent or retrieval frameworks (LangChain, LlamaIndex, CrewAI, AutoGen or similar), ready-made travel or booking templates, or no-code tools.
- **Free services only.** Every service you need is listed in Appendix A, and none of them needs a credit card. Do not pay for anything, and do not sign up for anything that asks for payment details.
- **Keys stay secret.** Read API keys from environment variables. Commit a `.env.example` file with empty values, never a real key. A key found in your repository costs 10 marks.
- **Cache everything.** Save every API response to disk with the time you received it, and reuse saved responses instead of calling again. Wait at least one second between calls to the same service. Free services are shared; a team that gets blocked has to work from its cache.
- **README.** Include a README file that explains how to install what your code needs, how to set the environment variables, and how to run each task and the assistant.
- **Numbers must have a source.** Every number your system shows a user must come from your processed data or from an API response. A number that an LLM produced on its own must be labelled as an LLM estimate. Prices must show when they were retrieved.
- **Describe places responsibly.** Talk about "reported incidents", not "dangerous neighbourhoods". Do not use the demographic fields some datasets contain (for example suspect or victim race, sex or age in the New York data) anywhere in your system.
- **Booking means search and compare.** Your system finds and compares hotel prices. It must not make real reservations or handle payment details.
- **Which LLM to use.** Your main LLM is `openai/gpt-oss-120b` on Groq (free; Appendix A). Use it in Tasks 2, 3, 5 and 8. Task 3 also needs a second model from a different provider: a Gemini Flash model, or a model you run on your own machine with Ollama. If Groq is unavailable, use a free OpenRouter model as a backup and say so in your report.
- **How to call an LLM.** Each call is one HTTPS request to the provider's chat endpoint (Appendix A) with your API key. Send a system message with the rules the model must follow and a user message with the question and any data, then read the reply from the JSON response. Set the temperature to 0 so the same request gives the same answer.

## Task 1. Incident Data Pipeline with Spark (18 Marks)

Build the data foundation every other task uses.

- **Ingest.** Download every incident report for your city from 1 January 2022 to 31 December 2024 through the city's open-data API (Appendix A). Page through the results with `$limit` and `$offset`. Register for a free app token so you are not throttled. Save the raw data as Parquet.
- **Clean with Spark.** Remove duplicate reports, rows without a date, and rows without a neighbourhood or valid coordinates. Keep only incidents inside your city. Report how many rows you started with and how many each step removed.
- **Classify.** Add a `category` column with three values: crimes against persons, crimes against property, and other. Document exactly how you mapped your city's offence field to these three values.
- **Summarise.** With Spark, build a table with one row per neighbourhood, year and month: total incidents, incidents in each category, and the three most common offence types.
- **Output:** `neighbourhood_month.parquet` and `t1_summary.txt` (row counts before and after each cleaning step, number of neighbourhoods, date range).

## Task 2. Monthly Neighbourhood Outlook (18 Marks)

For a month the user chooses (for example July), show which areas of the city had more reported incidents in that month in 2022–2024, and which had fewer.

- **Level.** For each neighbourhood, the average number of incidents in the chosen month across the three years, and its share of the city's total for that month.
- **Seasonal change.** For each neighbourhood, the ratio of its chosen-month average to its average over all months. A value above 1 means incidents rise in that month.
- **Lists.** The 5 neighbourhoods with the most incidents in the chosen month, the 5 with the largest seasonal increase, and the 5 with the fewest incidents. Show the persons/property split for each.
- **Grounded explanation.** Send the 15 rows to your main LLM. Put them in the user message as CSV or JSON text, and ask for a short traveler-friendly summary that uses only those numbers. Then check in code that every number in the summary appears in the rows you sent. Show the summary only if it passes; otherwise retry or show the table alone.
- **Output:** `t2_outlook_<month>.csv` and `t2_summary_<month>.md` for at least two different months.

## Task 3. Crime Levels from LLMs, Checked Against the Data (18 Marks)

Find out what LLMs claim about crime in your city, and how close those claims are to the real figures.

- **Ask without data.** Give an LLM the list of your city's neighbourhoods and ask it, with no data attached, to rate each one from 1 (fewest reported incidents) to 5 (most) and to estimate incidents per month. Require a JSON answer and validate it in code. Do this with both models: your main LLM (gpt-oss-120b on Groq) and your second model (Gemini or Ollama).
- **Compare.** Compare each model's answers with your Task 1 figures: the Spearman rank correlation between the LLM rating and the real monthly average, how many of the real top-5 neighbourhoods the LLM also put in its top 5, the median percentage error of its incident estimates, and any neighbourhood it skipped or invented.
- **Ask with data.** Repeat the question with both models, this time with your Task 1 monthly averages included in the user message as CSV text, and measure the same things again.
- **Conclusion.** In your report, say plainly whether an LLM alone could be trusted for this, and why your final system uses the data rather than the LLM's memory.
- **Output:** `t3_llm_answers.json`, `t3_comparison.csv` and `t3_metrics.txt`.

## Task 4. Hotel Search, Cheapest Option and Nearby Alternatives (24 Marks)

For a city, check-in date, number of nights, number of guests and nightly budget, find hotels and their prices.

- **Hotels.** Retrieve at least 50 hotels in your city with their coordinates (Appendix A). Use check-in dates in the future and within about 11 months: prices exist only for dates that can still be booked.
- **Prices by site.** For each hotel, get the nightly price from every booking site the API returns (for example Booking.com, Agoda, Trip.com, the hotel's own site), the cheapest site, and the total for the stay. Record the retrieval time.
- **Cheapest option.** The cheapest hotel within the budget, and the cheapest within the budget that is not in a neighbourhood from your Task 2 top-5 list for that month.
- **Neighbourhood of each hotel.** Download your city's neighbourhood boundaries (GeoJSON, Appendix A) and find the neighbourhood that contains each hotel. Write the point-in-polygon test yourself (the ray-casting method).
- **Nearby alternatives.** For a hotel the user picks, list every other hotel within 2 km with its cheapest price, distance and neighbourhood, cheapest first. Compute the distance yourself with the haversine formula.
- **When a service fails.** If the hotel API is down or stops answering, your system must say so and fall back to cached prices, labelled with their age. Appendix A lists a backup source.
- **Output:** `t4_hotels.csv` (hotel, coordinates, neighbourhood, price per site, cheapest site, total) and `t4_nearby.csv` for at least two chosen hotels.

## Task 5. Natural-Language Assistant in a Web App (20 Marks)

Put Tasks 2, 4, 6 and 8 behind one plain-English interface that runs in the browser.

- **Understand the request.** Your main LLM turns the user's message into JSON with these fields: `city`, `check_in`, `nights`, `guests`, `max_price_per_night`, `month`, `preferences`. Validate the JSON in code.
- **Ask when unsure.** If a required field is missing or unclear, ask the user a follow-up question instead of guessing. Politely decline requests about a city or topic your system does not cover.
- **Answer from facts only.** Run your Task 2, 4, 6 and 8 code, send only those results to your main LLM (as CSV or JSON text in the user message), and have it write the answer. Apply the same number check as in Task 2 before showing it.
- **Web app (required).** Build the interface as a Streamlit web app (Appendix A) that runs on your laptop and opens in the browser with `streamlit run app.py`. A command-line version is optional; the web app is what you use in the live demo. It must have:
  - **A chat page.** The user types requests and sees the conversation so far, including your follow-up questions. The conversation and the details collected so far must survive each new message (Streamlit reruns the whole script on every interaction, so keep them in `st.session_state`), and a button starts a new conversation.
  - **A map page.** The user picks a month and a nightly budget, and a map shows the Task 4 hotels and the Task 8 attractions in different colours, with the top 10 places and the top 5 neighbourhoods as tables below it.
  - **Sources on screen.** Every answer and table shows where its numbers come from and when hotel prices were retrieved (live or cached, with their age), and the map credits OpenStreetMap.
  - **No waiting on repeat work.** Loading data or calling an API again on every click is not acceptable; reuse your cache (`st.cache_data` helps) and show a spinner while something slow runs.
  - **Keys stay on the server side.** Read API keys from environment variables as everywhere else. Never show them on screen or ask the user to type them into the app.
- **Output:** `t5_transcripts.md`: at least five complete conversations, including one with a missing field and one out-of-scope request.

## Task 6. Best Month to Visit (8 Marks)

Use the `city_temperature.csv` file from Homework 2 and Homework 4 (your city is in it) together with your Task 1 table.

- For each month: the city's average temperature over 2020–2024, its distance from a comfortable 70 °F, and the city's average monthly incident total in 2022–2024.
- **Recommendation.** Rank the months with a scoring rule your team defines and justifies, and recommend the top three.
- **Output:** `t6_best_months.csv` and the scoring rule in your report.

## Task 7. Evaluating the System (12 Marks)

- **Test set.** At least 20 requests: the examples in Appendix B plus your own, with the correct JSON fields for each written down by hand before you run them.
- **Measure.** How often the extracted fields match your hand labels; how often answers pass the number check; how often the assistant correctly asks a follow-up or declines; and the time and number of API calls per request.
- **Output:** `t7_evaluation.csv` and a results table with a short failure analysis in your report.

## Task 8. Places to Visit and Best Neighbourhoods (22 Marks)

For a month the user chooses, recommend places to visit and neighbourhoods to stay in or explore, using OpenStreetMap together with your Task 2 and Task 4 results.

- **Attractions.** Retrieve your city's attractions from OpenStreetMap through the free Overpass API (Appendix A): museums, galleries, viewpoints, zoos, aquariums, theme parks, places tagged as attractions, and named parks. Keep at least 30 with a name and coordinates, and record whether each one has a Wikipedia article (its `wikipedia` or `wikidata` tag). Find the neighbourhood of each attraction with your Task 4 ray-casting code.
- **Context for each attraction.** Its neighbourhood's average reported incidents in the chosen month (Task 2), the number of your Task 4 hotels within 1 km, and the cheapest of those hotels with its nightly price. Compute distances with your haversine function.
- **Best places to visit.** Rank the attractions with a scoring rule your team defines and justifies (for example: a Wikipedia article, reported incidents in the area that month, hotels nearby) and list the top 10.
- **Best neighbourhoods.** For each neighbourhood: the number of attractions, the average reported incidents in the chosen month, the number of hotels within the user's budget, and their median nightly price. Rank the neighbourhoods with your own justified rule and recommend the top 5.
- **Grounded explanation.** Send the top 10 attractions and top 5 neighbourhoods to your main LLM as CSV or JSON text, ask for a short traveler-friendly summary, and apply the same number check as in Task 2. Describe neighbourhoods responsibly, as in the ground rules.
- **In the assistant and the web app.** Your Task 5 assistant must answer questions such as "What are the best places to visit in July?" from these results, and the map page of your web app must show them.
- **Output:** `t8_attractions_<month>.csv`, `t8_neighbourhoods_<month>.csv` and `t8_summary_<month>.md` for at least two different months.

## Report (30 Marks) and Responsible Use (10 Marks)

One PDF report of 10 to 15 pages, not counting the AI use appendix. It is marked as follows.

| Report section | Marks |
|---|---|
| Architecture diagram, data sources (with retrieval dates) and data cleaning | 6 |
| Spark processing: the Task 1 pipeline, row counts, category mapping | 6 |
| Prompts and checks: each prompt, the JSON validation, the number check, the Task 3 conclusion | 6 |
| Results of Tasks 2 to 8, including the scoring rules for Tasks 6 and 8 and the Task 7 results table with a short failure analysis | 8 |
| Limitations, and a contribution table saying who did what | 4 |
| Responsible use (marked separately) | 10 |

- **Responsible use (10).** A section of the report on: why reported incidents are not the same as risk to a visitor; how labelling neighbourhoods, and recommending some over others in Task 8, can stigmatise the people who live there; what your LLM comparison showed about relying on LLMs for facts; and the terms of use of the services you called.

## AI Use Disclosure (Required)

You may use AI assistants such as ChatGPT, Claude, Gemini or Copilot to learn, plan, debug or draft, as long as every member understands and can explain all of the submitted work. This section is about the AI tools your team used while building the project, not the LLMs inside your system. If you use them, you must disclose them in full.

- **AI use appendix.** Add an appendix to the report listing each tool, the member who used it, what it was used for (which tasks and which files), and what you checked or changed yourselves. If your team used no AI tools, say so in one sentence.
- **Full chat transcripts.** Submit the complete transcript of every AI chat you used, from the first message to the last, without editing or removing anything. To save one, open the chat in your browser, press Ctrl + P (Windows or Linux) or Cmd + P (Mac), and choose Save as PDF as the printer. Check that the PDF contains the whole conversation, including long code blocks.
- **Where to put them.** In a folder named `ai_transcripts` inside your ZIP, one PDF per chat, named `<Member>-<Tool>-<Number>.pdf` (for example `Ahmed-ChatGPT-01.pdf`). For tools without a chat window, such as code completion in an editor, describe the use in the appendix instead.
- **If something is missing.** Work produced with AI help that is not disclosed with a full transcript is treated as undisclosed assistance: the affected tasks may receive 0, and the case may be handled under the course's academic integrity policy.

## Live Demo

Every team shows its working system live to the TAs in a scheduled 10-minute session, in person. Sign up for a slot on the demo sign-up sheet. Online (MS Teams) demos are offered only in genuine, documented emergencies, such as a medical or family emergency; travel plans and schedule conflicts do not qualify. The system runs on a team member's laptop, in your web app; the TAs install nothing. The demo is worth 20 marks and is required: a team that does not attend receives 0 for the whole project.

- **Before the session.** Clone your submitted code into a fresh folder, add the cache and your API keys, and check that everything runs. Your web app must be fully working before the demo: the TAs will ask you to type queries into it, and it must answer them live. The demo must use the code you submitted; changes made after submission are not graded.
- **Overview.** Your architecture diagram and a few numbers about your city's data. Keep slides to a minimum.
- **Scripted run, in this order:**
  1. The Task 2 outlook for a month the TAs name.
  2. A Task 4 hotel search for dates the TAs name: first with live API calls, then the same request answered from your cache. The live search may use a smaller set of hotels (for example 20) so that it finishes in about a minute.
  3. Nearby alternatives for a hotel the TAs pick from your list.
  4. The Task 6 best months, and one Task 3 comparison of an LLM estimate with your data.
  5. The Task 8 best places and neighbourhoods for a month the TAs name, on the map page of your web app.
- **Unseen requests.** The TAs will ask you to type two requests into the chat page of your web app. One of them will be missing information, and the assistant should ask for it.
- **Questions.** The TAs ask each team member about the code. Make sure you understand every part of the code, not only the part you wrote.
- **If a service is down.** Run the same steps from your cache, with cached prices labelled with their age. This is not penalised.

## Submission Instructions

One member submits a single ZIP archive for the team containing:

- The source code and the README file.
- The cache of API responses, if it is under 200 MB; otherwise a link to it.
- Every output file named in Tasks 1 to 8.
- The report as a PDF, including the AI use appendix.
- The `ai_transcripts` folder with the full chat transcripts as PDFs (see AI Use Disclosure).

Do not include API keys or the full raw incident data. Name the archive `<GroupNumber>-<City>-GP2.zip`, using your group number and assigned city, for example `Group07-Chicago-GP2.zip`. Failure to follow the submission instructions will result in a deduction of marks.

## Appendix A. Free Data Sources and APIs

None of these needs a credit card. If a service stops working, tell the instructor at once.

### Incident data (Socrata API: no key needed; a free app token avoids throttling)

| City | Incident reports | Neighbourhood field | Boundaries (for Task 4) |
|---|---|---|---|
| Chicago | data.cityofchicago.org/resource/ijzp-q8t2.json | `community_area` | Community areas, dataset igwz-8jzy (also gives the names) |
| New York | data.cityofnewyork.us/resource/qgea-i56i.json | `addr_pct_cd` (police precinct) | Police Precincts, dataset y76i-bdw7 |
| San Francisco | data.sf.gov/resource/wg3w-h783.json | `analysis_neighborhood` | Analysis Neighborhoods, dataset j2bu-swwd |
| Seattle | data.seattle.gov/resource/tazs-3rd5.json | `neighborhood` | SPD Micro Community Policing Plans (City of Seattle GIS, GeoJSON download) |

Queries accept `$where`, `$select`, `$group`, `$limit` and `$offset`, so test small requests before the full download. Some rows have no neighbourhood or coordinates; Task 1 removes them.

### Hotel prices

- **Xotelo (primary):** free, no key. `data.xotelo.com/api/list?location_key=…` returns hotels with coordinates; `data.xotelo.com/api/rates?hotel_key=…&chk_in=…&chk_out=…` returns nightly prices by booking site, including Booking.com. Location keys: Chicago `g35805`, New York `g60763`, San Francisco `g60713`, Seattle `g60878`. It has no published rate limit, so cache and throttle.
- **SerpApi Google Hotels (backup):** 250 free searches a month with a free account.

### Places to visit (Task 8)

- **OpenStreetMap Overpass API:** free, no key. Send an Overpass QL query to `https://overpass-api.de/api/interpreter` with your city's bounding box, for example for `tourism=museum`, `tourism=attraction` or `leisure=park`. Use `out center` so ways and areas come back with one coordinate. Keep queries small, identify your program with a User-Agent header, and cache the result. The data is © OpenStreetMap contributors (ODbL), so credit OpenStreetMap in your web app and report.

### Web app (Task 5)

- **Streamlit:** free and open source; install it with `pip install streamlit` and start your app with `streamlit run app.py`. It opens at http://localhost:8501 and reloads when you save the file. Elements you will likely need: `st.chat_input` and `st.chat_message` (chat page), `st.tabs` or a `pages` folder (two pages), `st.selectbox` and `st.number_input` (month and budget), `st.map` (map; it takes a table of latitude and longitude with optional colour and size columns), `st.dataframe` (tables), `st.session_state` (keeps the conversation between reruns), `st.cache_data` (avoids repeating slow work) and `st.spinner`. Documentation and tutorials: docs.streamlit.io.
- **Run it locally.** Do not deploy the app to a public site: it would need your API keys on someone else's server. The demo runs on a team member's laptop.

### LLMs

| Provider and role | Free allowance | Chat endpoint | How to get access |
|---|---|---|---|
| Groq: main LLM (`openai/gpt-oss-120b`) | About 30 requests a minute, 1,000 a day | `https://api.groq.com/openai/v1/chat/completions` | Free account and API key at console.groq.com |
| Google Gemini: second model for Task 3 (a Flash model) | Free tier; limits shown in Google AI Studio | Use Google's `google-genai` Python package | Free API key in Google AI Studio. Do not send personal information |
| Ollama: second model for Task 3 (alternative to Gemini) | Unlimited; runs on your own machine | `http://localhost:11434/v1/chat/completions` | Install Ollama, then download a model, e.g. `ollama pull llama3.2` |
| OpenRouter: backup only | 20 requests a minute, 50 a day on `:free` models | `https://openrouter.ai/api/v1/chat/completions` | Free account and API key at openrouter.ai |

Groq, Ollama and OpenRouter accept the same request format, so the same code works for all three by changing the endpoint and the model name.

### Other

- **Temperatures:** `city_temperature.csv` from Homework 2 and Homework 4.

## Appendix B. Starter Requests for Task 7

Change the city names to your team's city and the dates to future dates. Keep the Miami request as it is: every team's assistant must decline it.

- "Cheapest hotel in Chicago for two nights from 12 March, two adults, under $150 a night."
- "I'm visiting San Francisco in July. Which areas had the most reported incidents that month?"
- "Find me a hotel near Union Square for three nights next weekend and show me cheaper ones nearby."
- "When is the best month to visit Seattle?"
- "Book me something nice in New York." (missing dates and budget: the assistant should ask)
- "What's the safest hotel in Miami?" (city not covered: the assistant should decline)
- "Compare Booking.com and Agoda prices for the cheapest three hotels in my city next month."
- "Which neighbourhoods saw incidents rise the most in December?"
- "What are the best places to visit in Seattle in July?"
- "Which neighbourhood is best to stay in for museums, under $200 a night?" (missing month: the assistant should ask)

*Good luck!*
