"""Exchange rates (BR-08, EXP-16).

Odoo falls back to a later rate, and then to 1, when no rate exists on or
before a date. The app refuses instead.
"""


def strict_rate(env, currency, company, on_date):
    """Company currency per one unit of ``currency`` on ``on_date``.

    :return: ``(rate, rate_date)`` or ``None`` when no rate exists on or before
        the date.
    """
    if currency == company.currency_id:
        return 1.0, on_date
    record = env['res.currency.rate'].sudo().search([
        ('currency_id', '=', currency.id),
        ('name', '<=', on_date),
        ('company_id', 'in', (False, company.root_id.id)),
    ], order='name desc, company_id', limit=1)
    if not record:
        return None
    rate = env['res.currency'].sudo()._get_conversion_rate(
        currency, company.currency_id, company, on_date)
    return rate, record.name
