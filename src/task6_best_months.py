import calendar

import pandas as pd

from src.config import CITY, END_YEAR, INCIDENT_TABLE, OUTPUT_DIR, START_YEAR, TEMPERATURE_FILE

TEMP_START_YEAR, TEMP_END_YEAR = 2020, 2024
MISSING_TEMP = -99  # the file's code for a missing reading; real readings can be below 0 F
COMFORT_TEMP_F = 70
TEMP_WEIGHT, INCIDENT_WEIGHT = 0.7, 0.3
YEARS = END_YEAR - START_YEAR + 1
TOP_SIZE = 3


def get_temperatures() -> pd.Series:

    days = pd.read_csv(TEMPERATURE_FILE, usecols=["City", "Month", "Year", "AvgTemperature"])
    days = days[(days["City"] == CITY) & days["Year"].between(TEMP_START_YEAR, TEMP_END_YEAR)
                & (days["AvgTemperature"] != MISSING_TEMP)]
    return days.groupby("Month")["AvgTemperature"].mean()


def get_incidents() -> pd.Series:

    rows = pd.read_parquet(INCIDENT_TABLE, columns=["year", "month", "incidents"])
    rows = rows[rows["year"].between(START_YEAR, END_YEAR)]
    totals = rows.groupby(["year", "month"])["incidents"].sum()
    return totals.groupby("month").sum() / YEARS


def scale(values: pd.Series) -> pd.Series:
    return (values.max() - values) / (values.max() - values.min())


def best_months() -> pd.DataFrame:
 
    table = pd.DataFrame({"avg_temp_f": get_temperatures(), "avg_incidents": get_incidents()})
    table["temp_distance_f"] = (table["avg_temp_f"] - COMFORT_TEMP_F).abs()
    table["score"] = 100 * (TEMP_WEIGHT * scale(table["temp_distance_f"])
                            + INCIDENT_WEIGHT * scale(table["avg_incidents"]))
    table = table.rename_axis("month").reset_index()
    table = table.sort_values(["score", "temp_distance_f"], ascending=[False, True], ignore_index=True)
    table["rank"] = table.index + 1
    table = table[["month", "avg_temp_f", "temp_distance_f", "avg_incidents", "score", "rank"]]
    return table.round({"avg_temp_f": 1, "temp_distance_f": 1, "avg_incidents": 1, "score": 1})


def main() -> None:
    table = best_months()
    table.to_csv(OUTPUT_DIR / "t6_best_months.csv", index=False)
    print(f"Best {TOP_SIZE} months to visit {CITY}:")
    for row in table.head(TOP_SIZE).itertuples():
        print(f"{row.rank}. {calendar.month_name[row.month]}: score {row.score}, average {row.avg_temp_f} F "
              f"({row.temp_distance_f} F from {COMFORT_TEMP_F} F), {row.avg_incidents:,.1f} reported incidents")


if __name__ == "__main__":
    main()
