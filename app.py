"""SafeStay web app (Task 5): chat page and map page. Run with `streamlit run app.py`."""

import calendar
import datetime as dt
import json

import pandas as pd
import pydeck as pdk
import streamlit as st

from src import task5_assistant as assistant
from src.config import CITY, COMMUNITY_AREAS, END_YEAR, INCIDENT_TABLE, START_YEAR

# Hotel searches stay uncached here so their live/cached price labels stay true; Task 4 caches API responses itself.
RUNNERS = {intent: run if intent == "hotels" else st.cache_data(show_spinner=False)(run)
           for intent, run in assistant.RUNNERS.items()}
HOTEL_COLOUR, PLACE_COLOUR = [37, 99, 235], [22, 163, 74]  # blue, green
AREA_LOW, AREA_HIGH = (255, 237, 213), (194, 65, 12)  # area shading: light to dark orange
BASEMAP_SOURCE = "Basemap © CARTO, map data © OpenStreetMap contributors"
BOUNDARY_SOURCE = "Community-area boundaries: Chicago Data Portal"


def md(text: str) -> str:
    """Streamlit renders $...$ as LaTeX; prices need a literal dollar sign."""
    return text.replace("$", r"\$")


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


@st.cache_data(show_spinner=False)
def load_hotels():
    return assistant.task_function("task4_hotels", "load_hotels")()


@st.cache_data(show_spinner=False)
def load_places(month: int, budget: float):
    return assistant.task_function("task8_attractions", "recommend")(month, budget)


def _round(coords, digits: int = 5):
    """GeoJSON coordinates rounded to ~1 m, which roughly halves what is sent to the browser."""
    return round(coords, digits) if isinstance(coords, (int, float)) else [_round(c, digits) for c in coords]


@st.cache_data(show_spinner=False)
def area_shapes(month: int) -> dict:
    """Community areas as GeoJSON, each shaded by its average reported incidents in `month` (Task 1 table).

    Features carry `name`, `detail` and `fill`; the collection's `bbox` is [west, south, east, north].
    """
    table = pd.read_parquet(INCIDENT_TABLE, columns=["community_area", "month", "incidents"])
    average = table[table["month"] == month].groupby("community_area")["incidents"].mean()
    low, high = average.min(), average.max()
    shapes = json.loads(COMMUNITY_AREAS.read_text())
    xs, ys = [], []
    for feature in shapes["features"]:
        props, geometry = feature["properties"], feature["geometry"]
        value = average.get(int(props["area_numbe"]), 0.0)
        t = (value - low) / (high - low) if high > low else 0.0
        fill = [round(a + (b - a) * t) for a, b in zip(AREA_LOW, AREA_HIGH)]
        feature["properties"] = {
            "name": props["community"].title(),
            "detail": f"{value:.0f} reported incidents in {calendar.month_name[month]} "
                      f"(average of {START_YEAR}-{END_YEAR})",
            "fill": [*fill, 170],
        }
        geometry["coordinates"] = _round(geometry["coordinates"])
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        xs += [x for polygon in polygons for x, _ in polygon[0]]
        ys += [y for polygon in polygons for _, y in polygon[0]]
    shapes["bbox"] = [min(xs), min(ys), max(xs), max(ys)]
    return shapes


def point_layer(points: pd.DataFrame, colour: list[int]) -> pdk.Layer:
    """Dots for rows with name, detail, lat and lon."""
    return pdk.Layer("ScatterplotLayer", points[["name", "detail", "lat", "lon"]], pickable=True,
                     get_position=["lon", "lat"], get_fill_color=colour, get_line_color=[255, 255, 255],
                     stroked=True, line_width_min_pixels=1, get_radius=80, radius_min_pixels=5,
                     radius_max_pixels=12)


def map_page() -> None:
    st.title(f"{CITY} map: hotels and places to visit")
    left, right = st.columns(2)
    month = left.selectbox("Month", range(1, 13), index=dt.date.today().month - 1,
                           format_func=lambda m: calendar.month_name[m])
    budget = float(right.number_input("Maximum price per night (USD)", min_value=20, value=200, step=10))

    shapes = area_shapes(month)
    layers = [pdk.Layer("GeoJsonLayer", shapes, pickable=True, auto_highlight=True,
                        get_fill_color="properties.fill", get_line_color=[90, 90, 90, 200],
                        line_width_min_pixels=1, highlight_color=[255, 255, 255, 90])]
    legend = [f"Shading: average reported incidents per community area in {calendar.month_name[month]} "
              f"({START_YEAR}-{END_YEAR}); darker means more."]
    sources = [assistant.INCIDENT_SOURCE, BOUNDARY_SOURCE, BASEMAP_SOURCE]
    attractions = neighbourhoods = None
    with st.spinner("Loading hotels and places..."):
        try:
            hotels, meta = load_hotels()
            hotels = hotels[hotels["cheapest_price"] <= budget]
            hotels = hotels.assign(detail=[f"from ${p:,.0f} per night" for p in hotels["cheapest_price"]])
            layers.append(point_layer(hotels, HOTEL_COLOUR))
            legend.append("Blue: hotels within budget.")
            sources.append(f"Hotel prices (Xotelo): {assistant.price_age(meta)}")
        except assistant.TaskUnavailable as e:
            st.info(str(e))
        try:
            attractions, neighbourhoods, meta = load_places(month, budget)
            layers.append(point_layer(attractions.assign(detail="top 10 place to visit"), PLACE_COLOUR))
            legend.append("Green: top 10 places to visit.")
            sources.append(assistant.OSM_SOURCE)
        except assistant.TaskUnavailable as e:
            st.info(str(e))

    west, south, east, north = shapes["bbox"]
    view = pdk.ViewState(latitude=(south + north) / 2, longitude=(west + east) / 2, zoom=9.6,
                         min_zoom=9.3, max_zoom=15)
    st.pydeck_chart(pdk.Deck(layers, initial_view_state=view, map_style="light",
                             tooltip={"text": "{name}\n{detail}"}), height=650)
    st.caption(md(" ".join(legend)))
    if attractions is not None:
        st.subheader(f"Top 10 places to visit in {calendar.month_name[month]}")
        st.dataframe(attractions, hide_index=True)
        st.subheader(f"Top 5 neighbourhoods in {calendar.month_name[month]}")
        st.dataframe(neighbourhoods, hide_index=True)
    st.caption(md("Sources: " + "; ".join(sources)))


st.set_page_config(page_title=f"SafeStay {CITY}")
st.navigation([st.Page(chat_page, title="Chat", default=True), st.Page(map_page, title="Map")]).run()
