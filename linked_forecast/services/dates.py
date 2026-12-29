"""Month arithmetic shared by every calculation of the app."""
from datetime import date, timedelta


def month_start(day):
    return date(day.year, day.month, 1)


def add_months(day, count):
    index = day.year * 12 + (day.month - 1) + count
    return date(index // 12, index % 12 + 1, 1)


def months_between(start, end):
    """Whole months from ``start`` to ``end`` (negative if ``end`` is earlier)."""
    return (end.year - start.year) * 12 + (end.month - start.month)


def month_end(day):
    return add_months(day, 1) - timedelta(days=1)


def month_range(first, last):
    """First days of every month from ``first`` to ``last`` inclusive."""
    first, last = month_start(first), month_start(last)
    return [add_months(first, i) for i in range(max(0, months_between(first, last) + 1))]


def month_label(day):
    return day.strftime('%b %Y')
