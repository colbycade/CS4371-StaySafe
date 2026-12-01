"""Reference-stay dates used by the map's hotel-price snapshot."""

import datetime as dt

from src.config import REFERENCE_STAY_GUESTS, REFERENCE_STAY_NIGHTS


def reference_stay(
    month: int,
    today: dt.date | None = None,
) -> tuple[dt.date, dt.date, int, int]:
    """Return the reference stay for a month: tomorrow when still in the current month,
    otherwise the first day of its next occurrence.
    """
    if not 1 <= month <= 12:
        raise ValueError("month must be between 1 and 12")

    today = today or dt.date.today()
    year = today.year
    check_in = dt.date(year, month, 1)
    tomorrow = today + dt.timedelta(days=1)
    # If the month is the same as today, and tomorrow is still in that month, use tomorrow as check-in.
    if month == today.month and tomorrow.month == month:
        check_in = tomorrow
    # Otherwise, if the check-in date is in the past, use the first of the month next year.
    elif check_in <= today:
        check_in = dt.date(year + 1, month, 1)

    check_out = check_in + dt.timedelta(days=REFERENCE_STAY_NIGHTS)
    return check_in, check_out, REFERENCE_STAY_NIGHTS, REFERENCE_STAY_GUESTS
