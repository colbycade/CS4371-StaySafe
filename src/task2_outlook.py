"""Task 2: monthly neighbourhood outlook from the Task 1 table (reported incidents per community area and month).

Run `python -m src.task2_outlook [MONTH ...]` (month numbers; default 1 and 7) to write
outputs/t2_outlook_<month>.csv and outputs/t2_summary_<month>.md for each month.
"""

import argparse
import calendar

import pandas as pd

from src.config import CITY, END_YEAR, GROQ_MODEL, INCIDENT_TABLE, OUTPUT_DIR, START_YEAR
from src.utils.llm import grounded_chat

YEARS = END_YEAR - START_YEAR + 1
LIST_SIZE = 5
MOST, INCREASE, FEWEST = "most reported incidents", "largest seasonal increase", "fewest reported incidents"

MONTHLY = pd.read_parquet(INCIDENT_TABLE, columns=["community_area", "neighbourhood", "month", "incidents",
                                                   "persons", "property"])

SUMMARY_SYSTEM = f"""You write short, traveler-friendly summaries for SafeStay, a trip planner for {CITY}.
The user message holds {LIST_SIZE * 3} rows (CSV) about reported incidents by neighbourhood in one month.
Rules:
- Use only numbers from the user message; you may round them. Do not calculate new numbers (no sums,
  differences or percentages) and do not number list items.
- Say "reported incidents". Never call a place safe, unsafe or dangerous, and never mention demographics.
- Mention that busy areas with many residents, workers or visitors report more incidents.
- At most 150 words: plain text or a short bulleted list."""


def get_levels(month: int) -> pd.DataFrame:
    """For each neighbourhood, the average number of incidents in the chosen month across the three years, and its share of the city's total for that month.

    Columns: community_area, neighbourhood, avg_incidents, avg_persons, avg_property, share_pct; most incidents first.
    """
    rows = MONTHLY[MONTHLY["month"] == month]
    levels = (rows.groupby(["community_area", "neighbourhood"])[["incidents", "persons", "property"]].sum()
              / YEARS).add_prefix("avg_").reset_index()
    levels["share_pct"] = 100 * levels["avg_incidents"] / levels["avg_incidents"].sum()
    return levels.sort_values(["avg_incidents", "neighbourhood"], ascending=[False, True], ignore_index=True)


def get_seasonal_change(month: int) -> pd.DataFrame:
    """For each neighbourhood, the ratio of its chosen-month average to its average over all months. A value above 1 means incidents rise in that month.

    Columns: community_area, neighbourhood, avg_incidents, avg_all_months, seasonal_ratio; largest ratio first.
    """
    change = get_levels(month)[["community_area", "neighbourhood", "avg_incidents"]]
    all_months = MONTHLY.groupby("community_area")["incidents"].sum() / (12 * YEARS)
    change["avg_all_months"] = change["community_area"].map(all_months)
    change["seasonal_ratio"] = change["avg_incidents"] / change["avg_all_months"]
    return change.sort_values(["seasonal_ratio", "neighbourhood"], ascending=[False, True], ignore_index=True)


def neighbourhood_table(month: int) -> pd.DataFrame:
    """Level, seasonal change and persons/property split for every neighbourhood, rounded; most incidents first."""
    change = get_seasonal_change(month)[["community_area", "avg_all_months", "seasonal_ratio"]]
    table = get_levels(month).merge(change, on="community_area")
    table["persons_pct"] = 100 * table["avg_persons"] / table["avg_incidents"]
    table["property_pct"] = 100 * table["avg_property"] / table["avg_incidents"]
    table = table[["neighbourhood", "avg_incidents", "share_pct", "avg_all_months", "seasonal_ratio",
                   "avg_persons", "avg_property", "persons_pct", "property_pct"]]
    return table.round({"avg_incidents": 1, "share_pct": 2, "avg_all_months": 1, "seasonal_ratio": 2,
                        "avg_persons": 1, "avg_property": 1, "persons_pct": 1, "property_pct": 1})


def get_lists(month: int) -> pd.DataFrame:
    """The 5 neighbourhoods with the most incidents in the chosen month, the 5 with the largest seasonal increase, and the 5 with the fewest incidents. Show the persons/property split for each.

    One row per list entry (15 rows; a neighbourhood can appear in two lists), with a `list` column first.
    """
    table = neighbourhood_table(month)
    picks = {
        MOST: table.head(LIST_SIZE),
        INCREASE: table.sort_values(["seasonal_ratio", "neighbourhood"], ascending=[False, True]).head(LIST_SIZE),
        FEWEST: table.sort_values(["avg_incidents", "neighbourhood"]).head(LIST_SIZE),
    }
    return pd.concat([rows.assign(list=name) for name, rows in picks.items()], ignore_index=True)[
        ["list", *table.columns]]


def summarise(month: int, lists: pd.DataFrame) -> str | None:
    """Traveler-friendly summary of the `get_lists` rows, or None if it fails the number check twice."""
    name = calendar.month_name[month]
    data = (
        f"Month: {name}. Every figure is an average for {name} over {START_YEAR}-{END_YEAR}, from {CITY} "
        "Data Portal crime reports.\n"
        f"Lists ({LIST_SIZE} neighbourhoods each): {MOST}, {INCREASE}, {FEWEST}.\n"
        "Columns: avg_incidents = average reported incidents in the month; share_pct = percent of the city's "
        "reported incidents that month; avg_all_months = the neighbourhood's average over all months; "
        "seasonal_ratio = avg_incidents / avg_all_months (above 1 means more reported incidents than usual); "
        "avg_persons and avg_property = crimes against persons and against property; persons_pct and "
        "property_pct = their percent of the neighbourhood's reported incidents.\n\n"
        f"Rows (CSV):\n{lists.to_csv(index=False)}"
    )
    return grounded_chat(SUMMARY_SYSTEM, data)


def write_outputs(month: int) -> tuple[pd.DataFrame, str | None]:
    """Write t2_outlook_<month>.csv and t2_summary_<month>.md; return the rows and the summary (None if rejected)."""
    name = calendar.month_name[month]
    csv_path = OUTPUT_DIR / f"t2_outlook_{name.lower()}.csv"
    lists = get_lists(month)
    lists.to_csv(csv_path, index=False)
    summary = summarise(month, lists)
    if summary is None:
        body = ("No summary: the model's answer failed the number check on both attempts, so only the table "
                f"(`{csv_path.name}`) is shown.")
    else:
        body = (f"{summary}\n\nNumber check: passed. Every number above appears in the {len(lists)} rows sent "
                f"to {GROQ_MODEL} (`{csv_path.name}`).")
    (OUTPUT_DIR / f"t2_summary_{name.lower()}.md").write_text(
        f"# Reported incidents by neighbourhood in {CITY}, {name} ({START_YEAR}-{END_YEAR} average)\n\n{body}\n\n"
        f"Source: {CITY} Data Portal crime reports {START_YEAR}-{END_YEAR} (Task 1 table).\n")
    return lists, summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("months", nargs="*", type=int, choices=range(1, 13), default=[1, 7], metavar="MONTH")
    for month in parser.parse_args().months:
        lists, summary = write_outputs(month)
        print(f"== {calendar.month_name[month]} ==")
        print(lists.to_string(index=False))
        print(summary or "(summary rejected by the number check)", end="\n\n")


if __name__ == "__main__":
    main()
