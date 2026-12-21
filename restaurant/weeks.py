"""Which week an order is for."""

from datetime import date, timedelta


def next_monday(today: date) -> date:
    """The Monday after `today` (if today is a Monday, a week later).

    The order is prepared on Sunday evening for the week that starts the next day.
    """
    return today + timedelta(days=7 - today.weekday())
