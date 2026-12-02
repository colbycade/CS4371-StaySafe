"""SafeStay web app (Task 5): a chat page and a "Plan your trip" page. Run with `streamlit run app.py`.

"Plan your trip" puts Tasks 2, 4, 6 and 8 behind one month picker: Task 6 marks the best months, the map shades
community areas by Task 2's reported incidents and shows Task 4 hotels and Task 8 places, and the tabs below hold
their tables. A part whose task function does not exist yet shows a "not available yet" note in its slot.
"""

import calendar
import datetime as dt
import json

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

from src import task2_outlook as task2
from src import task5_assistant as assistant
from src.config import CITY, COMMUNITY_AREAS, END_YEAR, GROQ_MODEL, START_YEAR
from src.utils.hotel_dates import reference_stay
from src.utils.llm import LLMError

# Hotel searches stay uncached here so their live/cached price labels stay true; Task 4 caches API responses itself.
RUNNERS = {intent: run if intent == "hotels" else st.cache_data(show_spinner=False)(run)
           for intent, run in assistant.RUNNERS.items()}
HOTEL_COLOUR, PLACE_COLOUR = [37, 99, 235], [22, 163, 74]  # blue, green
AREA_LOW, AREA_HIGH = (255, 237, 213), (194, 65, 12)  # area shading: light to dark orange
AREA_LINE, MOST_LINE = [90, 90, 90, 200], [17, 24, 39, 255]  # thin grey; near-black outline for Task 2's top 5
FOCUS_LINE = [124, 58, 237, 255]  # purple outline: the neighbourhood picked in a table
BASEMAP_SOURCE = "Basemap © CARTO, map data © OpenStreetMap contributors"
BOUNDARY_SOURCE = "Community-area boundaries: Chicago Data Portal"
RESPONSIBLE_NOTE = ("Reported incidents are not the same as risk to a visitor: busy areas with many residents, "
                    "workers and visitors report more.")
# Display names for Task 2 tables; the CSVs and the rows sent to the LLM keep the short column names.
OUTLOOK_COLUMNS = {
    "neighbourhood": st.column_config.TextColumn("Neighbourhood"),
    "avg_incidents": st.column_config.NumberColumn("Avg. reported incidents", format="%.1f"),
    "share_pct": st.column_config.NumberColumn("Share of city", format="%.2f%%"),
    "vs_usual_pct": st.column_config.NumberColumn("vs. a usual month", format="%+.0f%%"),
    "persons_pct": st.column_config.NumberColumn("Against persons", format="%.0f%%"),
    "property_pct": st.column_config.NumberColumn("Against property", format="%.0f%%"),
}


def md(text: str) -> str:
    """Streamlit renders $...$ as LaTeX; prices need a literal dollar sign."""
    return text.replace("$", r"\$")


# ---- Chat page ----

def show_message(msg: dict) -> None:
    st.markdown(md(msg["content"]))
    for title, table in msg.get("tables", {}).items():
        st.caption(title)
        st.dataframe(table, hide_index=True)
    if msg.get("sources"):
        st.caption(md("Sources: " + "; ".join(msg["sources"])))


def chat_page() -> None:
    st.title(f"SafeStay {CITY}")
    st.session_state.setdefault("messages", [])
    st.session_state.setdefault("fields", {})
    # Safari/WebKit: the empty chat textarea reports horizontal overflow, so a horizontal scrollbar eats its
    # height and clips the text. Its text wraps, so nothing is lost by hiding x-overflow.
    st.html("<style>[data-testid='stChatInputTextArea'] { overflow-x: hidden; }</style>")
    with st.sidebar:
        if st.button("New conversation"):
            st.session_state.messages, st.session_state.fields = [], {}
        st.caption("Details so far")
        st.json(st.session_state.fields)

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            show_message(msg)

    if prompt := st.chat_input(f"Ask about a stay in {CITY}"):
        with st.chat_message("user"):
            st.markdown(md(prompt))
        with st.chat_message("assistant"), st.spinner("Working on it..."):
            reply = assistant.respond(prompt, st.session_state.fields, st.session_state.messages, RUNNERS)
        st.session_state.fields = reply.fields
        st.session_state.messages += [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": reply.text, "tables": reply.tables, "sources": reply.sources},
        ]
        st.rerun()


# ---- Task results, cached across reruns ----

@st.cache_data(show_spinner=False)
def outlook_lists(month: int) -> pd.DataFrame:
    return task2.get_lists(month)


@st.cache_data(show_spinner=False)
def outlook_all(month: int) -> pd.DataFrame:
    return task2.neighbourhood_table(month)


@st.cache_data(show_spinner=False)
def outlook_summary(month: int) -> str | None:
    return task2.summarise(month, outlook_lists(month))


@st.cache_data(show_spinner=False)
def load_best_months() -> pd.DataFrame:
    return assistant.task_function("task6_best_months", "best_months")()


@st.cache_data(show_spinner=False)
def load_hotels(month: int, cache_day: dt.date) -> pd.DataFrame:
    """Cache by day because a current-month reference stay can roll to next year."""
    return assistant.task_function("task4_hotels", "load_hotels")(month)


@st.cache_data(show_spinner=False)
def load_places(month: int, budget: float):
    return assistant.task_function("task8_attractions", "recommend")(month, budget)


@st.cache_data(show_spinner=False)
def places_summary(month: int, budget: float) -> str | None:
    attractions, neighbourhoods = load_places(month, budget)
    return assistant.task_function("task8_attractions", "summarise")(month, attractions, neighbourhoods)


# ---- Map ----

def _round(coords, digits: int = 5):
    """GeoJSON coordinates rounded to ~1 m, which roughly halves what is sent to the browser."""
    return round(coords, digits) if isinstance(coords, (int, float)) else [_round(c, digits) for c in coords]


def _vs_usual(ratio: float) -> float:
    """Seasonal ratio as percent above (+) or below (-) the neighbourhood's usual month."""
    return (ratio - 1) * 100


def _outline(geometry: dict) -> list[list[float]]:
    """[lon, lat] points of the outer rings of a Polygon or MultiPolygon."""
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return [point for polygon in polygons for point in polygon[0]]


@st.cache_data(show_spinner=False)
def area_shapes(month: int) -> dict:
    """Community areas as GeoJSON, shaded by Task 2's average reported incidents in `month`.

    Features carry `name`, `detail`, `fill` and `most` (one of Task 2's 5 areas with the most reported incidents);
    the collection's `bbox` is [west, south, east, north].
    """
    levels = task2.get_levels(month).merge(task2.get_seasonal_change(month)[["community_area", "seasonal_ratio"]],
                                           on="community_area").set_index("community_area")
    lists = outlook_lists(month)
    most = set(lists.loc[lists["list"] == task2.MOST, "neighbourhood"])
    low, high = levels["avg_incidents"].min(), levels["avg_incidents"].max()
    name = calendar.month_name[month]
    shapes = json.loads(COMMUNITY_AREAS.read_text())
    xs, ys = [], []
    for feature in shapes["features"]:
        geometry = feature["geometry"]
        row = levels.loc[int(feature["properties"]["area_numbe"])]
        t = (row["avg_incidents"] - low) / (high - low) if high > low else 0.0
        fill = [round(a + (b - a) * t) for a, b in zip(AREA_LOW, AREA_HIGH)]
        in_most = row["neighbourhood"] in most
        feature["properties"] = {
            "name": row["neighbourhood"],
            "detail": f"{row['avg_incidents']:.0f} reported incidents in {name} ({row['share_pct']:.1f}% of the city), "
                      f"{_vs_usual(row['seasonal_ratio']):+.0f}% vs. its usual month"
                      + (f"; among the {task2.LIST_SIZE} with the most" if in_most else ""),
            "fill": [*fill, 170],
            "most": in_most,
        }
        geometry["coordinates"] = _round(geometry["coordinates"])
        points = _outline(geometry)
        xs += [x for x, _ in points]
        ys += [y for _, y in points]
    shapes["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
    return shapes


def point_layer(points: pd.DataFrame, colour: list[int]) -> pdk.Layer:
    """Dots for rows with name, detail, lat and lon."""
    return pdk.Layer("ScatterplotLayer", points[["name", "detail", "lat", "lon"]], pickable=True,
                     get_position=["lon", "lat"], get_fill_color=colour, get_line_color=[255, 255, 255],
                     stroked=True, line_width_min_pixels=1, get_radius=80, radius_min_pixels=5,
                     radius_max_pixels=12)


def trip_map(month: int, hotels: pd.DataFrame | None, attractions: pd.DataFrame | None,
             focus: str | None = None) -> None:
    """The map; `focus` names a neighbourhood to outline and zoom to."""
    shapes = area_shapes(month)
    # Per-feature line accessors ("properties.line", "properties.width") left the whole pydeck map blank, so the
    # top-5 outline is a second, unfilled layer with constant styling.
    most = {"type": "FeatureCollection", "features": [f for f in shapes["features"] if f["properties"]["most"]]}
    layers = [pdk.Layer("GeoJsonLayer", shapes, pickable=True, auto_highlight=True,
                        get_fill_color="properties.fill", get_line_color=AREA_LINE, line_width_min_pixels=1,
                        highlight_color=[255, 255, 255, 90]),
              pdk.Layer("GeoJsonLayer", most, filled=False, get_line_color=MOST_LINE, line_width_min_pixels=3)]
    legend = [f"Shading: average reported incidents in {calendar.month_name[month]} ({START_YEAR}-{END_YEAR}); "
              f"darker means more. Thick outline: the {task2.LIST_SIZE} areas with the most."]
    if focus is not None:
        feature = next(f for f in shapes["features"] if f["properties"]["name"] == focus)
        layers.append(pdk.Layer("GeoJsonLayer", {"type": "FeatureCollection", "features": [feature]}, filled=False,
                                get_line_color=FOCUS_LINE, line_width_min_pixels=4))
        legend.append(f"Purple outline: {focus} (selected row).")
    if hotels is not None:
        layers.append(point_layer(hotels.assign(
            detail=[
                f"from ${price:,.0f} per night, {neighbourhood}; {age}"
                for price, neighbourhood, age in zip(
                    hotels["cheapest_price"], hotels["neighbourhood"], hotels["price_age"])
            ]),
            HOTEL_COLOUR))
        legend.append("Blue: hotels within budget.")
    if attractions is not None:
        layers.append(point_layer(attractions.assign(detail="top 10 place to visit"), PLACE_COLOUR))
        legend.append("Green: top 10 places to visit.")
    if focus is None:
        west, south, east, north = shapes["bbox"]
        latitude, longitude, zoom = (south + north) / 2, (west + east) / 2, 9.6
    else:
        fit = pdk.data_utils.compute_view(_outline(feature["geometry"]))
        latitude, longitude, zoom = fit.latitude, fit.longitude, fit.zoom
    view = pdk.ViewState(latitude=latitude, longitude=longitude, zoom=zoom, min_zoom=9.3, max_zoom=15)
    st.pydeck_chart(pdk.Deck(layers, initial_view_state=view, map_style="light",
                             tooltip={"text": "{name}\n{detail}"}), height=620)
    st.caption(md(" ".join(legend)))


# ---- Plan your trip page ----

def outlook_view(table: pd.DataFrame) -> pd.DataFrame:
    """Task 2 rows with the columns OUTLOOK_COLUMNS labels."""
    return table.assign(vs_usual_pct=_vs_usual(table["seasonal_ratio"]).round(0))[list(OUTLOOK_COLUMNS)]


def area_table(table: pd.DataFrame, table_id: str, month: int) -> None:
    """A Task 2 table whose selected row becomes the map's focus (`st.session_state.map_focus`).

    Only one table holds a selection at a time: selecting a row resets the other tables by changing their keys.
    """
    versions = st.session_state.setdefault("area_table_versions", {})
    versions.setdefault(table_id, 0)
    key = f"areas_{table_id}_{month}_{versions[table_id]}"

    def select() -> None:
        rows = st.session_state[key]["selection"]["rows"]
        st.session_state.map_focus = (month, table["neighbourhood"].iloc[rows[0]]) if rows else None
        for other in versions:
            if other != table_id:
                versions[other] += 1

    st.dataframe(outlook_view(table), hide_index=True, column_config=OUTLOOK_COLUMNS, key=key,
                 on_select=select, selection_mode="single-row")


def show_summary(load, rows: str) -> None:
    """A number-checked LLM summary from `load()`, or a note saying why there is none."""
    try:
        summary = load()
    except assistant.TaskUnavailable as e:
        st.info(str(e))
    except LLMError as e:
        st.info(f"No summary: the language model is not available ({e}). The tables are complete.")
    else:
        if summary is None:
            st.info("No summary: the model's answer failed the number check twice, so only the tables are shown.")
        else:
            st.markdown(md(summary))
            st.caption(f"Written by {GROQ_MODEL}. Number check passed: every number in it appears in {rows}.")


def months_tab(months: pd.DataFrame, month: int, best: list[int]) -> None:
    data = months.assign(
        label=[calendar.month_abbr[m] for m in months["month"]],
        group=["Selected" if m == month else "Best 3" if m in best else "Other" for m in months["month"]])
    chart = alt.Chart(data).mark_bar().encode(
        x=alt.X("label:N", sort=list(calendar.month_abbr)[1:], title=None),
        y=alt.Y("score:Q", title="Score (higher is better)"),
        color=alt.Color("group:N", title=None, legend=alt.Legend(orient="top"),
                        scale=alt.Scale(domain=["Selected", "Best 3", "Other"],
                                        range=["#c2410c", "#16a34a", "#9ca3af"])),
        tooltip=["label", "avg_temp_f", "avg_incidents", "score", "rank"])
    st.altair_chart(chart)
    st.dataframe(months.sort_values("rank"), hide_index=True)


def hotels_tab(hotels: pd.DataFrame, most: set[str]) -> None:
    hotels = hotels.sort_values("cheapest_price")
    outside = hotels[~hotels["neighbourhood"].isin(most)]
    left, right = st.columns(2)
    for column, label, rows in ((left, "Cheapest within budget", hotels),
                                (right, f"Cheapest outside the {task2.LIST_SIZE} areas with the most "
                                        "reported incidents", outside)):
        if rows.empty:
            column.metric(label, "none")
        else:
            column.metric(label, f"${rows['cheapest_price'].iloc[0]:,.0f}")
            column.caption(f"{rows['name'].iloc[0]} ({rows['neighbourhood'].iloc[0]})")
    st.dataframe(hotels[["name", "neighbourhood", "cheapest_price", "price_source", "retrieved_at", "price_age"]],
                 hide_index=True, column_config={
        "name": "Hotel", "neighbourhood": "Neighbourhood",
        "cheapest_price": st.column_config.NumberColumn("Cheapest per night", format="$%.0f"),
        "price_source": "Price source", "retrieved_at": "Retrieved at", "price_age": "Price age"})
    st.caption("Prices are reference prices, not quotes for your trip. For prices on your own dates, ask in Chat.")


def plan_page() -> None:
    st.title(f"Plan your trip: {CITY}")
    today = dt.date.today()
    sources = [assistant.INCIDENT_SOURCE, BOUNDARY_SOURCE, BASEMAP_SOURCE]

    # Task 6 marks the best months on the month picker.
    try:
        months, months_error = load_best_months(), None
        best = months.nsmallest(3, "rank")["month"].tolist()
        sources.append("Temperatures: city_temperature.csv (Homework 2/4), 2020-2024")
    except assistant.TaskUnavailable as e:
        months, months_error, best = None, str(e), []
    month = st.segmented_control(
        "Month", range(1, 13), default=today.month, key="plan_month",
        format_func=lambda m: f"{calendar.month_abbr[m]} ★" if m in best else calendar.month_abbr[m]) or today.month
    if best:
        st.caption(f"★ Best months to visit: {', '.join(calendar.month_name[m] for m in best)} (see All months).")
    stats = st.columns(5)
    budget = float(stats[0].number_input("Max price per night (USD)", min_value=20, value=200, step=10))
    name = calendar.month_name[month]

    hotels = attractions = neighbourhoods = None
    check_in, check_out, reference_nights, reference_guests = reference_stay(month, today)
    with st.spinner("Loading hotels and places..."):
        lists = outlook_lists(month)
        try:
            all_hotels = assistant.add_price_age_column(load_hotels(month, today))
            hotels = all_hotels[all_hotels["cheapest_price"] <= budget]
            sources.append("Hotel prices: Xotelo")
        except assistant.TaskUnavailable as e:
            hotels_error = str(e)
        try:
            attractions, neighbourhoods = load_places(month, budget)
            sources.append(assistant.OSM_SOURCE)
        except assistant.TaskUnavailable as e:
            places_error = str(e)
    if note := assistant.stale_price_note(*(t for t in (hotels, attractions, neighbourhoods) if t is not None)):
        st.warning(note)
    most = set(lists.loc[lists["list"] == task2.MOST, "neighbourhood"])
    # A row picked in a Neighbourhoods table (area_table) focuses the map until another month is chosen.
    focus = st.session_state.get("map_focus")
    if focus is not None and focus[0] != month:
        focus = st.session_state.map_focus = None

    month_row = months.set_index("month").loc[month] if months is not None else None
    stats[1].metric("Reported incidents", f"{outlook_all(month)['avg_incidents'].sum():,.0f}",
                    help=f"City-wide average for {name}, {START_YEAR}-{END_YEAR} (Task 2).")
    stats[2].metric("Average temperature", "—" if month_row is None else f"{month_row['avg_temp_f']:.0f} °F",
                    help="Average for the month, 2020-2024 (Task 6).")
    stats[3].metric("Month ranking", "—" if month_row is None else f"#{month_row['rank']:.0f} of 12",
                    help="Task 6 score; 1 is the best month to visit.")
    stats[4].metric("Hotels within budget", "—" if hotels is None else len(hotels), help="Task 4 hotels.")

    map_column, summary_column = st.columns([3, 2])
    with map_column:
        trip_map(month, hotels, attractions, focus and focus[1])
        st.caption(
            f"Hotel reference stay: {check_in:%Y-%m-%d} to {check_out:%Y-%m-%d}, "
            f"{reference_nights} nights, {reference_guests} guests."
        )
    with summary_column.container(height=620, border=False):
        st.subheader(f"{name} at a glance")
        with st.spinner("Writing the summary..."):
            show_summary(lambda: outlook_summary(month), f"the {len(lists)} Task 2 rows under Neighbourhoods")
        st.caption(RESPONSIBLE_NOTE)

    neighbourhood_tab, places_tab, hotel_tab, all_months_tab = st.tabs(
        ["Neighbourhoods", "Places to visit", "Hotels", "All months"])
    with neighbourhood_tab:
        st.subheader(f"Top {task2.LIST_SIZE} neighbourhoods to stay in or explore")
        if neighbourhoods is None:
            st.info(places_error)
        else:
            st.dataframe(neighbourhoods, hide_index=True)
        st.subheader(f"Reported incidents in {name}")
        for title in (task2.MOST, task2.INCREASE, task2.FEWEST):
            st.markdown(f"**{task2.LIST_SIZE} with the {title}**")
            area_table(lists[lists["list"] == title], title, month)
        with st.expander("All neighbourhoods"):
            area_table(outlook_all(month), "all", month)
        st.caption(f"Click a row to show that neighbourhood on the map. Averages for {name} over "
                   f"{START_YEAR}-{END_YEAR}. vs. a usual month: {name} compared with the "
                   "neighbourhood's average over all months. Against persons / property: share of its reported "
                   f"incidents in each category. {RESPONSIBLE_NOTE}")
    with places_tab:
        if attractions is None:
            st.info(places_error)
        else:
            with st.spinner("Writing the summary..."):
                show_summary(lambda: places_summary(month, budget), "the tables below")
            st.subheader(f"Top 10 places to visit in {name}")
            st.dataframe(attractions, hide_index=True)
    with hotel_tab:
        if hotels is None:
            st.info(hotels_error)
        else:
            hotels_tab(hotels, most)
    with all_months_tab:
        if months is None:
            st.info(months_error)
        else:
            months_tab(months, month, best)

    st.caption(md("Sources: " + "; ".join(sources)))


PLAN_PAGE = st.Page(plan_page, title="Plan your trip", url_path="plan")
page = st.navigation([st.Page(chat_page, title="Chat", default=True), PLAN_PAGE])
# One page-config call per run: a "centered" call followed by a "wide" one inside the page left the plan page
# narrow on some reruns.
st.set_page_config(page_title=f"SafeStay {CITY}", layout="wide" if page.url_path == PLAN_PAGE.url_path else "centered")
page.run()
