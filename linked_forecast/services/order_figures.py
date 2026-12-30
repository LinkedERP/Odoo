"""Order calculations (Technical Design 6.2, BR-01 to BR-04).

One implementation, used by the review screen, the validation and the split
at submission. Amounts exclude VAT and are in the order currency. The
accounting date of an invoice decides on which side of the cut-off it falls.

Exchange difference. An invoice in another currency than the order counts at
the amount booked. A line invoiced in full by quantity can then show a small
value that will never be invoiced. Where that value is within the tolerance of
the company, it is reported as the exchange difference of the order and is not
part of the remaining value. Invoiced above the order value is left to BR-04.
"""
from collections import defaultdict

from odoo.tools import float_compare

EXCESS_TYPES = ('tm', 'recurring')
TYPE_LABELS = {
    'tm': 'Time and material',
    'milestone': 'Milestone',
    'fixed': 'Fixed price upfront',
    'recurring': 'Recurring/SLA',
}


def _lob_shares(line, lob_account_ids):
    """LOB accounts of an order line with their percentages.

    :return: list of ``(analytic_account_id or False, fraction)`` adding up to 1.
    """
    shares = defaultdict(float)
    for key, percentage in (line.analytic_distribution or {}).items():
        for account_id in (int(part) for part in str(key).split(',') if part):
            if account_id in lob_account_ids:
                shares[account_id] += percentage or 0.0
    total = sum(shares.values())
    if total <= 0:
        return [(False, 1.0)]
    if total > 100.0 or abs(total - 100.0) < 0.005:
        return [(account_id, value / total) for account_id, value in shares.items()]
    result = [(account_id, value / 100.0) for account_id, value in shares.items()]
    result.append((False, 1.0 - total / 100.0))
    return result


def compute(env, orders, cutoff):
    """Figures of each order at a cut-off date.

    Posted invoices are read with elevated rights; the caller has checked that
    the user is the salesperson or a Managing Director (Technical Design 5.1).

    :return: dict ``{order_id: figures}``
    """
    orders = orders.sudo()
    result = {}
    if not orders:
        return result
    sale_lines = orders.order_line.filtered(lambda l: not l.display_type)
    invoice_lines = env['account.move.line'].sudo().search([
        ('sale_line_ids', 'in', sale_lines.ids),
        ('display_type', '=', 'product'),
        ('move_id.move_type', 'in', ('out_invoice', 'out_refund')),
        ('parent_state', 'in', ('posted', 'draft')),
    ]) if sale_lines else env['account.move.line'].sudo()

    per_line = defaultdict(lambda: {
        'amount_cutoff': 0.0, 'amount_current': 0.0, 'amount_draft': 0.0,
        'qty_posted': 0.0, 'qty_cutoff': 0.0, 'other_currency': False})
    sale_line_ids = set(sale_lines.ids)
    for inv_line in invoice_lines:
        move = inv_line.move_id
        sign = -1.0 if move.move_type == 'out_refund' else 1.0
        for sale_line in inv_line.sale_line_ids:
            if sale_line.id not in sale_line_ids:
                continue
            amount = sign * inv_line.price_subtotal
            if inv_line.currency_id != sale_line.currency_id:
                if sale_line.currency_id == inv_line.company_currency_id:
                    # The amount as booked, at the rate the invoice was posted with. A rate
                    # loaded for that day afterwards must not change the invoiced amount.
                    amount = -inv_line.balance
                else:
                    amount = inv_line.currency_id._convert(
                        amount, sale_line.currency_id, move.company_id, move.date)
            quantity = sign * inv_line.product_uom_id._compute_quantity(
                inv_line.quantity, sale_line.product_uom_id, round=False
            ) if inv_line.product_uom_id and sale_line.product_uom_id else sign * inv_line.quantity
            bucket = per_line[sale_line.id]
            if move.state == 'draft':
                bucket['amount_draft'] += amount
            elif move.date <= cutoff:
                bucket['amount_cutoff'] += amount
                bucket['qty_cutoff'] += quantity
                bucket['qty_posted'] += quantity
                if inv_line.currency_id != sale_line.currency_id:
                    bucket['other_currency'] = True
            else:
                bucket['amount_current'] += amount
                bucket['qty_posted'] += quantity

    lob_ids_by_company = {}
    for order in orders:
        company = order.company_id
        if company.id not in lob_ids_by_company:
            plan = company.lf_lob_plan_id
            lob_ids_by_company[company.id] = set(env['account.analytic.account'].sudo().search(
                [('plan_id', 'child_of', plan.id)]).ids) if plan else set()
        lob_ids = lob_ids_by_company[company.id]
        currency = order.currency_id
        rounding = currency.rounding or 0.01
        tolerance = max(company.lf_exchange_tolerance or 0.0, 0.0) / 100.0
        figures = {
            'order_value': 0.0, 'invoiced_cutoff': 0.0, 'invoiced_current': 0.0,
            'draft_invoiced': 0.0, 'uninvoiced': 0.0, 'uninvoiced_detail': [],
            'exchange_difference': 0.0,
            'line_overbilled': False, 'types': [], 'lines': [], 'missing_lob': False,
        }
        fiscal_position = order.fiscal_position_id
        for line in order.order_line:
            if line.display_type:
                continue
            bucket = per_line[line.id]
            figures['invoiced_cutoff'] += bucket['amount_cutoff']
            figures['invoiced_current'] += bucket['amount_current']
            figures['draft_invoiced'] += bucket['amount_draft']
            if line.is_downpayment:
                continue
            figures['order_value'] += line.price_subtotal
            engagement = line._lf_engagement_type()
            if engagement not in figures['types']:
                figures['types'].append(engagement)
            quantity_state = float_compare(bucket['qty_cutoff'], line.product_uom_qty,
                                           precision_rounding=line.product_uom_id.rounding or 0.01)
            if quantity_state > 0:
                figures['line_overbilled'] = True
            line_remaining = line.price_subtotal - bucket['amount_cutoff']
            if (tolerance and bucket['other_currency'] and quantity_state == 0
                    and float_compare(line_remaining, 0.0, precision_rounding=rounding) > 0
                    and float_compare(line_remaining, line.price_subtotal * tolerance,
                                      precision_rounding=rounding) <= 0):
                figures['exchange_difference'] += line_remaining
                line_remaining = 0.0
            if line.product_id.invoice_policy == 'delivery':
                open_qty = line.qty_delivered - bucket['qty_posted']
                if float_compare(open_qty, 0.0, precision_rounding=line.product_uom_id.rounding or 0.01) > 0:
                    unit_price = (line.price_subtotal / line.product_uom_qty) if line.product_uom_qty \
                        else line.price_unit * (1 - (line.discount or 0.0) / 100.0)
                    value = currency.round(open_qty * unit_price)
                    figures['uninvoiced'] += value
                    figures['uninvoiced_detail'].append(
                        '%s: %s %s (%s)' % (line.name.split('\n')[0][:60], round(open_qty, 2),
                                            line.product_uom_id.name or '', currency.format(value)))
            accounts = line.product_id.product_tmpl_id.with_company(company).get_product_accounts(
                fiscal_pos=fiscal_position) if line.product_id else {}
            account = accounts.get('income') or company.income_account_id
            lobs = _lob_shares(line, lob_ids)
            if any(not lob_id for lob_id, _share in lobs):
                figures['missing_lob'] = True
            figures['lines'].append({
                'line_id': line.id,
                'subtotal': line.price_subtotal,
                'remaining': line_remaining,
                'type': engagement,
                'allows_excess': engagement in EXCESS_TYPES,
                'account_id': account.id if account else False,
                'lobs': lobs,
            })
        for key in ('order_value', 'invoiced_cutoff', 'invoiced_current', 'draft_invoiced', 'uninvoiced',
                    'exchange_difference'):
            figures[key] = currency.round(figures[key])
        figures['remaining'] = currency.round(
            figures['order_value'] - figures['invoiced_cutoff'] - figures['exchange_difference'])
        figures['is_overbilled'] = bool(
            float_compare(figures['invoiced_cutoff'], figures['order_value'], precision_rounding=rounding) > 0
            or figures['line_overbilled'])
        figures['has_uninvoiced'] = float_compare(figures['uninvoiced'], 0.0, precision_rounding=rounding) > 0
        figures['allows_excess'] = any(t in EXCESS_TYPES for t in figures['types'])
        result[order.id] = figures
    return result


def groups_for_split(figures):
    """Groups of order lines by income account, LOB and excess rule (6.6)."""
    groups = {}
    for line in figures['lines']:
        for lob_id, share in line['lobs']:
            key = (line['account_id'], lob_id, line['allows_excess'])
            group = groups.setdefault(key, {
                'key': key, 'remaining': 0.0, 'order_value': 0.0,
                'allows_excess': line['allows_excess']})
            group['remaining'] += max(line['remaining'], 0.0) * share
            group['order_value'] += line['subtotal'] * share
    return list(groups.values())
