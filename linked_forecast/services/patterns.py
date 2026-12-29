"""Expense patterns (Technical Design 7.2 and 7.3, BR-11 and BR-12).

Pure functions: the screen, the validation and the submission all call these.
"""
from .dates import months_between

PATTERNS = [
    ('average', 'Average of recent actuals'),
    ('fixed', 'Fixed amount'),
    ('qty_rate', 'Quantity x rate'),
    ('growing', 'Growing quantity x rate'),
    ('periodic', 'Periodic (quarterly or annual)'),
    ('once', 'Once-off'),
    ('nil', 'Nil'),
]


def average(actuals):
    """Average of recent actuals.

    :param actuals: list of ``(amount, month_excluded, excluded_part)``, one per
        closed month in the window. A month without postings is passed as 0.
    :return: the average, or ``None`` when every month is excluded.
    """
    included = [(amount, part) for amount, excluded, part in actuals if not excluded]
    if not included:
        return None
    return sum(amount - (part or 0.0) for amount, part in included) / len(included)


def pattern_amount(pattern, month, *, average_amount=0.0, amount=0.0, quantity=0.0,
                   rate=0.0, quantity_step=0.0, start_month=None, interval_months=0):
    """Amount of one month under a pattern (Table 19), before any override."""
    if pattern == 'average':
        return average_amount or 0.0
    if pattern == 'fixed':
        return amount or 0.0
    if pattern == 'qty_rate':
        return (quantity or 0.0) * (rate or 0.0)
    if pattern == 'nil':
        return 0.0
    if not start_month:
        return 0.0
    elapsed = months_between(start_month, month)
    if pattern == 'growing':
        if elapsed < 0:
            return 0.0
        return ((quantity or 0.0) + (quantity_step or 0.0) * elapsed) * (rate or 0.0)
    if pattern == 'periodic':
        if elapsed < 0 or not interval_months or interval_months < 1:
            return 0.0
        return (amount or 0.0) if elapsed % interval_months == 0 else 0.0
    if pattern == 'once':
        return (amount or 0.0) if elapsed == 0 else 0.0
    return 0.0


def propose_pattern(monthly):
    """Propose a pattern from monthly amounts of the first import (7.6).

    :param monthly: dict ``{month (date): amount}`` covering consecutive months.
    :return: dict of expense line values.
    """
    months = sorted(monthly)
    values = [round(monthly[m] or 0.0, 2) for m in months]
    filled = [(m, v) for m, v in zip(months, values) if v]
    if not filled:
        return {'pattern': 'nil'}
    if len(filled) == 1:
        return {'pattern': 'once', 'amount': filled[0][1], 'start_month': filled[0][0]}
    distinct = {v for _m, v in filled}
    if len(filled) == len(months) and len(distinct) == 1:
        return {'pattern': 'fixed', 'amount': values[0]}
    if len(distinct) == 1:
        gaps = {months_between(a[0], b[0]) for a, b in zip(filled, filled[1:])}
        if len(gaps) == 1 and gaps != {1}:
            return {'pattern': 'periodic', 'amount': filled[0][1], 'start_month': filled[0][0],
                    'interval_months': gaps.pop()}
    if len(filled) == len(months) and len(values) >= 3:
        steps = {round(b - a, 2) for a, b in zip(values, values[1:])}
        if len(steps) == 1 and steps != {0.0}:
            step = steps.pop()
            # Stored as quantity x rate with a rate of 1; the owner refines it.
            return {'pattern': 'growing', 'quantity': values[0], 'quantity_step': step,
                    'rate': 1.0, 'start_month': months[0]}
    # No regular shape: the most frequent amount as fixed, the rest as overrides.
    common = max(distinct, key=lambda v: sum(1 for x in values if x == v))
    return {'pattern': 'fixed', 'amount': common,
            'overrides': {m: v for m, v in zip(months, values) if v != common}}
