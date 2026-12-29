"""Split of a forecast by income account and LOB (Technical Design 6.6, BR-09)."""


def allocate(groups, monthly, *, all_groups_excess=False, precision=2):
    """Split monthly forecast amounts over groups of order lines.

    :param groups: list of dicts with ``key`` (hashable), ``remaining``,
        ``order_value`` and ``allows_excess``.
    :param monthly: dict ``{month: amount}`` entered by the director.
    :param all_groups_excess: True for an overbilled order kept open; an excess
        then goes to all groups.
    :return: dict ``{(month, key): amount}``; for each month the amounts add up
        exactly to the amount entered.
    """
    if not groups:
        return {}
    total = sum(monthly.values())
    remaining = {g['key']: max(g['remaining'], 0.0) for g in groups}
    value = {g['key']: max(g['order_value'], 0.0) for g in groups}
    total_remaining = sum(remaining.values())
    weights = dict.fromkeys(remaining, 0.0)

    base = min(abs(total), total_remaining) if total_remaining > 0 else 0.0
    if base:
        for key in weights:
            weights[key] += base * remaining[key] / total_remaining
    excess = abs(total) - base
    if excess > 0 or not base:
        eligible = [g['key'] for g in groups if all_groups_excess or g['allows_excess']]
        if not eligible or not sum(value[k] for k in eligible):
            eligible = list(weights)
        eligible_value = sum(value[k] for k in eligible)
        portion = excess if excess > 0 else 1.0
        for key in eligible:
            share = value[key] / eligible_value if eligible_value else 1.0 / len(eligible)
            weights[key] += portion * share
    weight_total = sum(weights.values())
    if not weight_total:
        weights = dict.fromkeys(weights, 1.0)
        weight_total = float(len(weights))
    shares = {key: weight / weight_total for key, weight in weights.items()}
    largest = max(shares, key=lambda k: shares[k])

    result = {}
    for month, amount in monthly.items():
        allocated = 0.0
        for key, share in shares.items():
            part = round(amount * share, precision)
            result[(month, key)] = part
            allocated += part
        difference = round(amount - allocated, precision)
        if difference:
            result[(month, largest)] = round(result[(month, largest)] + difference, precision)
    return {k: v for k, v in result.items() if v}
