from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare, float_is_zero
from odoo.tools.misc import format_date

from ..services import order_figures
from ..services.dates import add_months, month_label, month_range, month_start

QUOTE_DAYS = 7

# Fields a user may write. Everything else is calculated by the app, so that
# the figures behind a validation cannot be altered through the API (NFR-03).
USER_FIELDS = {
    'quote_response', 'order_response', 'overbilled_response', 'delivery_response',
    'entry_response', 'expense_response', 'reason_id', 'comment', 'assumption',
    'overbilled_reason', 'delivery_reason', 'expected_month', 'amount_ids', 'link_order_id',
    'aid_start', 'aid_months', 'aid_amount', 'aid_quantity', 'aid_rate',
    'exp_pattern', 'exp_amount', 'exp_quantity', 'exp_rate', 'exp_quantity_step',
    'exp_start_month', 'exp_interval_months', 'exp_lob_id', 'exp_currency_id',
    'exp_assumption', 'exp_partner_id', 'exp_description',
}
# Values a user may choose directly. The others are set by the action concerned.
USER_VALUES = {
    'quote_response': (False, 'no_action'),
    'order_response': (False, 'forecast', 'nil'),
    'overbilled_response': (False, 'keep_open'),
    'entry_response': (False, 'confirm', 'amend'),
}


class LinkedForecastItem(models.Model):
    _name = 'linked.forecast.item'
    _description = 'Forecast Item'
    _order = 'step, is_required desc, name, id'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    review_id = fields.Many2one('linked.forecast.review', required=True, index=True, readonly=True, ondelete='cascade')
    cycle_id = fields.Many2one(related='review_id.cycle_id', store=True, index=True)
    company_id = fields.Many2one(related='review_id.company_id', store=True, index=True)
    owner_id = fields.Many2one(related='review_id.user_id', store=True, index=True, string='Director')
    review_state = fields.Selection(related='review_id.state')
    month = fields.Date(related='review_id.month', string='Cycle Month')
    cutoff_date = fields.Date(related='review_id.cutoff_date')
    kind = fields.Selection([
        ('quote', 'Quote'), ('order', 'Sales order'), ('entry', 'No sales order'), ('expense', 'Expense'),
    ], required=True, readonly=True, index=True)
    order_id = fields.Many2one('sale.order', string='Quote or Order', readonly=True, index=True, ondelete='cascade')
    entry_id = fields.Many2one('linked.forecast.entry', string='Entry', readonly=True, index=True, ondelete='cascade')
    expense_id = fields.Many2one('linked.forecast.expense', string='Expense Line', readonly=True, index=True, ondelete='cascade')
    partner_id = fields.Many2one('res.partner', compute='_compute_name', store=True)
    description = fields.Char(compute='_compute_name', store=True)
    step = fields.Integer(readonly=True, index=True)
    step_name = fields.Char(compute='_compute_step_name')
    is_required = fields.Boolean(readonly=True, default=True)
    is_overbilled = fields.Boolean(readonly=True)
    has_uninvoiced = fields.Boolean(readonly=True)
    order_completed = fields.Boolean(readonly=True, help='Completed in Odoo, with an amount invoiced this month (ORD-14).')
    order_state = fields.Selection(related='order_id.state', string='Odoo Status')
    validity_date = fields.Date(related='order_id.validity_date', string='Expiry Date')
    quote_included = fields.Boolean(related='order_id.lf_include_in_budget', string='Included in Budget')
    currency_id = fields.Many2one('res.currency', readonly=True)
    order_value = fields.Monetary(readonly=True)
    invoiced_cutoff = fields.Monetary(string='Invoiced to Cut-off', readonly=True)
    invoiced_current = fields.Monetary(string='Invoiced This Month', readonly=True)
    remaining = fields.Monetary(
        readonly=True, help='Order value, less invoiced to cut-off, less the exchange difference.')
    exchange_difference = fields.Monetary(
        readonly=True,
        help='Value of lines that are invoiced in full by quantity, with an invoice in another currency, '
             'that will not be invoiced. Within the tolerance of the company it is not remaining value.')
    uninvoiced = fields.Monetary(string='Delivered, Not Invoiced', readonly=True)
    uninvoiced_detail = fields.Text(readonly=True)
    draft_invoiced = fields.Monetary(string='Draft Invoices (Pending)', readonly=True)
    engagement_types = fields.Char(readonly=True)
    allows_excess = fields.Boolean(readonly=True)
    missing_lob = fields.Boolean(readonly=True)
    source_stamp = fields.Char(readonly=True, help='Last change of the Odoo record when displayed (ODO-06).')

    quote_response = fields.Selection([
        ('confirm', 'Confirmed'), ('cancel', 'Cancelled'), ('extend', 'Extended'), ('no_action', 'No action'),
    ], string='Quote Response', copy=False)
    overbilled_response = fields.Selection([
        ('close', 'Close the order'), ('keep_open', 'Keep open for further billing'),
    ], string='Overbilled: Decision', copy=False)
    overbilled_reason = fields.Text(string='Reason to Keep Open')
    delivery_response = fields.Selection([
        ('invoiced', 'Invoice raised'), ('defer', 'Invoice in a later month'), ('not_invoiced', 'Will not be invoiced'),
    ], string='Delivered: Decision', copy=False)
    delivery_reason = fields.Text(string='Reason Not Invoiced This Month')
    expected_month = fields.Date(string='Expected Invoice Month')
    order_response = fields.Selection([
        ('forecast', 'Forecast'), ('nil', 'Nil forecast'), ('close', 'Closed'),
    ], string='Forecast Response', copy=False)
    entry_response = fields.Selection([
        ('confirm', 'Confirm'), ('amend', 'Amend'), ('withdraw', 'Withdrawn'), ('link', 'Linked'), ('billed', 'Billed'),
    ], string='Entry Response', copy=False)
    expense_response = fields.Selection([
        ('accept', 'Accept'), ('amend', 'Amend'), ('nil', 'Confirm nil'),
    ], string='Expense Response', copy=False)
    response_summary = fields.Char(string='Response', compute='_compute_response_summary', store=True)
    reason_id = fields.Many2one('linked.forecast.reason', string='Reason')
    comment = fields.Text()
    assumption = fields.Text()
    replacement_order_id = fields.Many2one('sale.order', string='Replacement Order', readonly=True)
    link_order_id = fields.Many2one(
        'sale.order', string='Link to Quote or Order',
        domain="[('company_id', '=', company_id), ('state', 'in', ('draft', 'sent', 'sale'))]")

    amount_ids = fields.One2many('linked.forecast.amount', 'item_id', string='Monthly Amounts')
    total_forecast = fields.Monetary(compute='_compute_totals', store=True)
    total_year = fields.Monetary(string='Total This Financial Year', compute='_compute_totals', store=True)
    difference = fields.Monetary(string='Forecast Less Remaining', compute='_compute_totals', store=True)
    previous_item_id = fields.Many2one('linked.forecast.item', string='Previous Forecast', readonly=True, ondelete='set null')
    previous_amount_ids = fields.One2many(related='previous_item_id.amount_ids', string='Previous Monthly Amounts')
    previous_assumption = fields.Text(related='previous_item_id.assumption', string='Previous Assumption')
    done = fields.Boolean(readonly=True, index=True)
    issues = fields.Text(string='Outstanding', readonly=True)
    extension_count = fields.Integer(compute='_compute_extensions')
    extension_history = fields.Text(compute='_compute_extensions')

    # Entry aids (FCT-07)
    aid_start = fields.Date(string='Start Month')
    aid_months = fields.Integer(string='Number of Months', default=1)
    aid_amount = fields.Monetary(string='Monthly Amount')
    aid_quantity = fields.Float(string='Quantity')
    aid_rate = fields.Monetary(string='Rate')

    # Expense line, shown and edited on the item
    exp_account_id = fields.Many2one(related='expense_id.account_id', string='Account')
    exp_level = fields.Selection(related='expense_id.level')
    exp_partner_id = fields.Many2one(related='expense_id.partner_id', readonly=False, string='Vendor')
    exp_description = fields.Char(related='expense_id.description', readonly=False, string='Vendor Description')
    exp_pattern = fields.Selection(related='expense_id.pattern', readonly=False, string='Pattern')
    exp_amount = fields.Float(related='expense_id.amount', readonly=False, string='Amount')
    exp_quantity = fields.Float(related='expense_id.quantity', readonly=False, string='Quantity ')
    exp_rate = fields.Float(related='expense_id.rate', readonly=False, string='Rate ')
    exp_quantity_step = fields.Float(related='expense_id.quantity_step', readonly=False, string='Quantity Added per Month')
    exp_start_month = fields.Date(related='expense_id.start_month', readonly=False, string='Start Month ')
    exp_interval_months = fields.Integer(related='expense_id.interval_months', readonly=False, string='Every (Months)')
    exp_lob_id = fields.Many2one(related='expense_id.lob_id', readonly=False, string='LOB')
    lob_plan_id = fields.Many2one(related='company_id.lf_lob_plan_id')
    exp_currency_id = fields.Many2one(related='expense_id.currency_id', readonly=False, string='Line Currency')
    exp_assumption = fields.Text(related='expense_id.assumption', readonly=False, string='Expense Assumption')
    exp_average = fields.Float(related='expense_id.average', string='Average')
    exp_confirmed = fields.Boolean(related='expense_id.confirmed')
    exp_actual_ids = fields.One2many(related='expense_id.recent_actual_ids', string='Recent Actuals')
    exp_override_ids = fields.One2many(related='expense_id.override_ids', string='Single-Month Overrides')

    _review_order_unique = models.UniqueIndex(
        '(review_id, order_id) WHERE order_id IS NOT NULL', 'This quote or order is already in the review.')
    _review_entry_unique = models.UniqueIndex(
        '(review_id, entry_id) WHERE entry_id IS NOT NULL', 'This entry is already in the review.')
    _review_expense_unique = models.UniqueIndex(
        '(review_id, expense_id) WHERE expense_id IS NOT NULL', 'This expense line is already in the review.')
    _one_source = models.Constraint(
        'CHECK((order_id IS NOT NULL)::int + (entry_id IS NOT NULL)::int + (expense_id IS NOT NULL)::int = 1)',
        'A forecast item has exactly one source.')

    # ------------------------------------------------------------------
    # Computed fields
    # ------------------------------------------------------------------
    @api.depends('order_id.name', 'order_id.partner_id', 'entry_id.name', 'entry_id.partner_id',
                 'expense_id.name', 'expense_id.partner_id', 'order_id.client_order_ref')
    def _compute_name(self):
        for item in self:
            if item.order_id:
                order = item.order_id.sudo()
                item.name = order.name
                item.partner_id = order.partner_id
                item.description = order.client_order_ref or (
                    order.order_line.filtered(lambda l: not l.display_type)[:1].name or '').split('\n')[0][:80]
            elif item.entry_id:
                item.name = item.entry_id.name
                item.partner_id = item.entry_id.partner_id
                item.description = item.entry_id.name
            else:
                expense = item.expense_id.sudo()
                item.name = expense.name
                item.partner_id = expense.partner_id
                item.description = expense.description or False

    def _compute_step_name(self):
        from .review import STEPS
        labels = dict(STEPS)
        for item in self:
            item.step_name = '%s. %s' % (item.step, labels.get(item.step, '')) if item.step else False

    @api.depends('quote_response', 'order_response', 'overbilled_response', 'delivery_response',
                 'entry_response', 'expense_response', 'kind', 'order_id.lf_include_in_budget')
    def _compute_response_summary(self):
        for item in self:
            parts = []
            for name in ('quote_response', 'overbilled_response', 'delivery_response',
                         'order_response', 'entry_response', 'expense_response'):
                if item[name]:
                    parts.append(dict(item._fields[name]._description_selection(self.env))[item[name]])
            if item.kind == 'quote' and item.order_id.sudo().lf_include_in_budget:
                parts.append(_('Included in budget'))
            item.response_summary = ', '.join(parts) or False

    @api.depends('amount_ids.amount', 'amount_ids.month', 'remaining', 'order_value', 'kind')
    def _compute_totals(self):
        for item in self:
            total = sum(item.amount_ids.mapped('amount'))
            item.total_forecast = total
            fy_end = item._lf_fy_end()
            item.total_year = sum(a.amount for a in item.amount_ids if fy_end and a.month <= fy_end)
            reference = item.order_value if item.kind == 'quote' else item.remaining
            item.difference = total - reference if item.kind in ('quote', 'order') else 0.0

    def _compute_extensions(self):
        Event = self.env['linked.forecast.event'].sudo()
        for item in self:
            events = Event.search([
                ('action', '=', 'quote_extended'), ('res_model', '=', 'sale.order'),
                ('res_id', '=', item.order_id.id)], order='id') if item.order_id else Event
            item.extension_count = len(events)
            item.extension_history = '\n'.join(
                '%s: %s -> %s. %s' % (format_date(self.env, e.create_date), e.old_value or '-',
                                       e.new_value or '-', e.note or '')
                for e in events) or False

    # ------------------------------------------------------------------
    # Create and write
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Forecast items are prepared by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        if self.env.su:
            return super().write(vals)
        forbidden = set(vals) - USER_FIELDS
        if forbidden:
            raise AccessError(_('These fields are calculated by the app: %s', ', '.join(sorted(forbidden))))
        for name, allowed in USER_VALUES.items():
            if name in vals and vals[name] not in allowed:
                # These responses update Odoo and are therefore made with a button, after a warning.
                raise UserError({
                    'order_response': _('To close an order, use the Close Order button on the item.'),
                    'overbilled_response': _('To close an overbilled order, use the Close Order button on the item.'),
                    'quote_response': _('Use the Confirm Quote, Extend Quote or Cancel Quote button on the item.'),
                    'entry_response': _('Use the Withdraw, Billed or Link button on the item.'),
                }[name])
        self.review_id._lf_check_editable()
        if {'order_response', 'overbilled_response', 'delivery_response'} & set(vals):
            self._lf_check_sequence()
        # Values of the expense line are written in one call, so that the
        # line is validated as a whole (EXP-14).
        vals = dict(vals)
        expense_vals = {name[4:]: vals.pop(name) for name in list(vals) if name.startswith('exp_')}
        if vals.get('expense_response') == 'nil':
            expense_vals['pattern'] = 'nil'
        result = super().write(vals) if vals else True
        expense_items = self.filtered(lambda i: i.kind == 'expense')
        if expense_vals and expense_items:
            expense_items.expense_id.write(expense_vals)
        if vals.get('expense_response'):
            expense_items.filtered(lambda i: not i.expense_id.confirmed).expense_id.sudo().write({'confirmed': True})
        self._lf_recheck()
        return result

    def unlink(self):
        if not self.env.su:
            raise AccessError(_('Forecast items cannot be deleted.'))
        return super().unlink()

    def _lf_check_sequence(self):
        """Order steps cannot start while a required quote response is outstanding (CYC-05)."""
        for review in self.filtered(lambda i: i.kind == 'order').review_id:
            waiting = review.item_ids.filtered(lambda i: i.kind == 'quote' and i.is_required and not i.done)
            if waiting:
                raise UserError(_(
                    'Respond to the quotes that require a response first: %s',
                    ', '.join(waiting.mapped('name'))))

    def _lf_has_response(self):
        self.ensure_one()
        return bool(self.quote_response or self.order_response or self.overbilled_response
                    or self.delivery_response or self.entry_response or self.expense_response)

    def action_open_form(self):
        """Open the item itself from the list on the review."""
        self.ensure_one()
        return self._lf_form_action()

    def _lf_form_action(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.name,
            'res_model': 'linked.forecast.item',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
        }

    # ------------------------------------------------------------------
    # Values from Odoo (6.2, 6.3)
    # ------------------------------------------------------------------
    @api.model
    def _lf_order_values(self, order, figures, today, completed, keep_step=False):
        is_quote = order.state in ('draft', 'sent')
        values = {
            'order_id': order.id,
            'currency_id': order.currency_id.id,
            'order_value': figures['order_value'],
            'invoiced_cutoff': figures['invoiced_cutoff'],
            'invoiced_current': figures['invoiced_current'],
            'remaining': figures['remaining'],
            'exchange_difference': figures['exchange_difference'],
            'uninvoiced': figures['uninvoiced'],
            'uninvoiced_detail': '\n'.join(figures['uninvoiced_detail']) or False,
            'draft_invoiced': figures['draft_invoiced'],
            'engagement_types': ', '.join(order_figures.TYPE_LABELS[t] for t in figures['types']) or False,
            'allows_excess': figures['allows_excess'],
            'missing_lob': figures['missing_lob'],
            'source_stamp': str(order.write_date),
            'order_completed': bool(completed),
        }
        if order.state == 'cancel':
            return values
        if is_quote:
            validity = order.validity_date
            values.update(
                kind='quote', step=1, is_overbilled=False, has_uninvoiced=False,
                is_required=not validity or (validity - today).days <= QUOTE_DAYS)
        else:
            values.update(
                kind='order', is_required=True,
                is_overbilled=figures['is_overbilled'], has_uninvoiced=figures['has_uninvoiced'])
            if not keep_step:
                if figures['is_overbilled']:
                    values['step'] = 2
                elif figures['has_uninvoiced']:
                    values['step'] = 3
                elif float_compare(figures['remaining'], 0.0, precision_rounding=order.currency_id.rounding) > 0:
                    values['step'] = 4
                else:
                    values['step'] = 5
        return values

    def _lf_fy_end(self):
        self.ensure_one()
        if not self.review_id or not self.review_id.month:
            return False
        return self.company_id._lf_fiscal_year(self.review_id.month)[1]

    def _lf_required_months(self):
        """Months the app asks for: the remaining months of the financial year (BR-07)."""
        self.ensure_one()
        month = self.review_id.month
        if self.kind == 'order' and self.order_completed:
            return [month]
        return month_range(month, self._lf_fy_end())

    def _lf_previous_item(self):
        self.ensure_one()
        domain = [('company_id', '=', self.company_id.id), ('review_id.month', '<', self.review_id.month)]
        if self.order_id:
            domain.append(('order_id', '=', self.order_id.id))
        elif self.entry_id:
            domain.append(('entry_id', '=', self.entry_id.id))
        else:
            return self.browse()
        return self.sudo().search(domain, order='id desc', limit=1)

    def _lf_prefill(self):
        """Offer the previous forecast and the months asked for (FCT-08, BR-03)."""
        Amount = self.env['linked.forecast.amount'].sudo()
        for item in self.sudo():
            if item.kind == 'expense':
                continue
            month = item.review_id.month
            previous = item._lf_previous_item()
            rows = {}
            values = {'aid_start': month}
            if previous:
                values['previous_item_id'] = previous.id
                if not item.assumption and previous.assumption:
                    values['assumption'] = previous.assumption
                for amount in previous.amount_ids:
                    if amount.month >= month and not amount.milestone_id:
                        rows[amount.month] = rows.get(amount.month, 0.0) + amount.amount
            wants_rows = item.kind in ('order', 'entry') or (
                item.kind == 'quote' and item.order_id.lf_include_in_budget)
            if wants_rows:
                for required in item._lf_required_months():
                    rows.setdefault(required, 0.0)
                if item.kind == 'order':
                    rows[month] = max(rows.get(month, 0.0), item.invoiced_current)
                if item.order_completed:
                    rows = {month: rows.get(month, 0.0)}
            item.write(values)
            existing = {a.month for a in item.amount_ids if not a.milestone_id}
            Amount.create([
                {'item_id': item.id, 'month': row_month, 'amount': amount}
                for row_month, amount in sorted(rows.items()) if row_month not in existing])

    def _lf_sync_milestones(self):
        """Propose open milestones in the month of their deadline (FCT-12, 6.7)."""
        Amount = self.env['linked.forecast.amount'].sudo()
        Milestone = self.env['project.milestone'].sudo()
        for item in self.sudo():
            if item.kind != 'order' or item.order_completed or not item.order_id:
                continue
            lines = item.order_id.order_line.filtered(
                lambda l: not l.display_type and not l.is_downpayment and l._lf_engagement_type() == 'milestone')
            if not lines:
                continue
            month = item.review_id.month
            rows = {a.milestone_id.id: a for a in item.amount_ids if a.milestone_id}
            for milestone in Milestone.search([('sale_line_id', 'in', lines.ids), ('is_reached', '=', False)]):
                deadline = milestone.deadline
                target = month_start(deadline) if deadline and deadline >= month else month
                row = rows.get(milestone.id)
                if not row:
                    line = milestone.sale_line_id
                    Amount.create({
                        'item_id': item.id, 'month': target, 'milestone_id': milestone.id,
                        'milestone_date': deadline,
                        'amount': item.currency_id.round((milestone.quantity_percentage or 0.0) * line.price_subtotal),
                    })
                elif row.milestone_date != deadline:
                    row.write({'milestone_date': deadline, 'month': target})

    def _lf_sync_expense_amounts(self):
        """Monthly result of the pattern of each expense line (7.3)."""
        Amount = self.env['linked.forecast.amount'].sudo()
        for item in self.sudo():
            if item.kind != 'expense':
                continue
            expense = item.expense_id
            month = item.review_id.month
            currency = expense._lf_forecast_currency()
            if item.currency_id != currency:
                item.currency_id = currency
            wanted = {m: currency.round(expense._lf_month_amount(m, month))
                      for m in month_range(month, item.company_id._lf_expense_horizon(month))}
            for amount in item.amount_ids:
                if amount.month in wanted:
                    value = wanted.pop(amount.month)
                    if float_compare(amount.amount, value, precision_rounding=currency.rounding):
                        amount.amount = value
                else:
                    amount.unlink()
            Amount.create([{'item_id': item.id, 'month': m, 'amount': v} for m, v in sorted(wanted.items())])

    # ------------------------------------------------------------------
    # Checks (6.5): one implementation for the screen and the submission
    # ------------------------------------------------------------------
    def _lf_recheck(self):
        for item in self.sudo():
            issues = item._lf_issues()
            values = {'done': not issues, 'issues': '\n'.join(issues) or False}
            if item.done != values['done'] or (item.issues or False) != values['issues']:
                super(LinkedForecastItem, item).write(values)

    def _lf_forecast_issues(self, reference, allow_excess, label):
        """Checks on monthly amounts, the assumption and the total."""
        self.ensure_one()
        issues = []
        currency = self.currency_id
        rounding = currency.rounding or 0.01
        month = self.review_id.month
        plain_months = {a.month for a in self.amount_ids}
        if any(a.month < month for a in self.amount_ids):
            issues.append(_('No forecast month may be before %s.', month_label(month)))
        missing = [m for m in self._lf_required_months() if m not in plain_months]
        if missing:
            issues.append(_('Enter an amount (or zero) for: %s.', ', '.join(month_label(m) for m in missing)))
        total = sum(self.amount_ids.mapped('amount'))
        if float_is_zero(total, precision_rounding=rounding) and not self.order_completed:
            issues.append(_('The forecast total is zero. Enter amounts or choose a nil forecast.'))
        if not (self.assumption or '').strip():
            issues.append(_('An assumption is required.'))
        if reference is not None:
            comparison = float_compare(total, reference, precision_rounding=rounding)
            if comparison < 0 and not self.reason_id and not self.order_completed:
                issues.append(_(
                    'The forecast is %(gap)s below the %(label)s. A reason is required (BR-05).',
                    gap=currency.format(reference - total), label=label))
            if comparison > 0 and not allow_excess:
                issues.append(_(
                    'The forecast is %(gap)s above the %(label)s. This is allowed only for time and '
                    'material or recurring items, or an overbilled order kept open (BR-06).',
                    gap=currency.format(total - reference), label=label))
        return issues

    def _lf_issues(self):
        """List of what is still outstanding on the item; empty when it is complete."""
        self.ensure_one()
        issues = []
        if self.kind == 'quote':
            order = self.order_id
            closed = self.quote_response in ('confirm', 'cancel') or order.state == 'cancel'
            if self.is_required and self.quote_response not in ('confirm', 'cancel', 'extend'):
                issues.append(_('Confirm, cancel or extend the quote.'))
            if order.lf_include_in_budget and not closed:
                if self.missing_lob:
                    issues.append(_('Complete the line of business on every quote line before including it.'))
                issues += self._lf_forecast_issues(self.order_value, self.allows_excess, _('quote value'))
        elif self.kind == 'order':
            issues += self._lf_order_issues()
        elif self.kind == 'entry':
            if self.entry_response in ('withdraw', 'link', 'billed'):
                return issues
            if self.entry_response not in ('confirm', 'amend'):
                issues.append(_('Confirm, amend, withdraw or link the entry.'))
            entry = self.entry_id
            if not (entry.partner_id and entry.account_id and entry.lob_id and entry.currency_id):
                issues.append(_('Customer, income account, LOB and currency are required on the entry.'))
            issues += self._lf_forecast_issues(None, True, '')
        else:
            issues += self._lf_expense_issues()
        return issues

    def _lf_order_issues(self):
        self.ensure_one()
        issues = []
        month = self.review_id.month
        closed = self.order_response == 'close' or self.order_completed
        if closed:
            # BR-10 and ORD-14: only the current-month amount is kept.
            if any(a.month > month for a in self.amount_ids):
                issues.append(_('Remove the amounts after %s; the order is closed.', month_label(month)))
            if not float_is_zero(self.invoiced_current, precision_rounding=self.currency_id.rounding or 0.01):
                current = sum(a.amount for a in self.amount_ids if a.month == month)
                if float_compare(current, self.invoiced_current,
                                 precision_rounding=self.currency_id.rounding or 0.01) < 0:
                    issues.append(_(
                        'Forecast at least the %s already invoiced this month (BR-03).',
                        self.currency_id.format(self.invoiced_current)))
                if not (self.assumption or '').strip():
                    issues.append(_('An assumption is required.'))
            return issues
        keep_open = False
        if self.is_overbilled:
            if self.overbilled_response != 'keep_open':
                issues.append(_('Overbilled: close the order, or keep it open with a reason.'))
            elif not (self.overbilled_reason or '').strip():
                issues.append(_('Overbilled: a reason is required to keep the order open.'))
            else:
                keep_open = True
        if self.has_uninvoiced:
            if not self.delivery_response:
                issues.append(_('Delivered, not invoiced: raise the invoice, or record why not.'))
            elif self.delivery_response == 'invoiced':
                if float_is_zero(self.draft_invoiced, precision_rounding=self.currency_id.rounding or 0.01):
                    issues.append(_('No draft invoice is pending. Raise the invoice or choose another response.'))
            else:
                if not (self.delivery_reason or '').strip():
                    issues.append(_('Delivered, not invoiced: a reason is required.'))
                if self.delivery_response == 'defer' and not self.expected_month:
                    issues.append(_('Delivered, not invoiced: the expected month is required.'))
        has_remaining = float_compare(
            self.remaining, 0.0, precision_rounding=self.currency_id.rounding or 0.01) > 0
        if self.order_response == 'forecast':
            issues += self._lf_forecast_issues(
                max(self.remaining, 0.0), self.allows_excess or keep_open, _('remaining value'))
        elif self.order_response == 'nil':
            if not has_remaining or self.is_overbilled:
                issues.append(_('A nil forecast applies only where value remains. Close the order or forecast further billing.'))
            if not self.reason_id:
                issues.append(_('A nil forecast needs a reason.'))
            if not (self.assumption or '').strip():
                issues.append(_('An assumption is required, also for a nil forecast.'))
            if not float_is_zero(sum(self.amount_ids.mapped('amount')),
                                 precision_rounding=self.currency_id.rounding or 0.01):
                issues.append(_('A nil forecast cannot carry amounts. Clear them or choose Forecast.'))
        elif has_remaining and not self.is_overbilled:
            issues.append(_('Forecast the remaining value, record a nil forecast, or close the order.'))
        else:
            issues.append(_('Close the order, or forecast further billing.'))
        return issues

    def _lf_expense_issues(self):
        self.ensure_one()
        issues = []
        expense = self.expense_id
        if not self.expense_response:
            if not expense.confirmed:
                issues.append(_('Imported line: confirm it by accepting, amending or confirming nil.'))
            else:
                issues.append(_('Accept the proposal, amend it, or confirm nil.'))
        if not expense.lob_id:
            issues.append(_('A line of business is required (EXP-17).'))
        if expense.pattern == 'average' and expense.average_missing:
            issues.append(_('No month is included in the average. Choose a pattern.'))
        if expense.pattern != 'average' and not (expense.assumption or '').strip():
            issues.append(_('A written assumption is required for any basis other than the average (EXP-14).'))
        if self.expense_response == 'nil' and expense.pattern != 'nil':
            issues.append(_('The pattern was changed after nil was confirmed. Choose Accept or Amend.'))
        if expense.pattern in ('growing', 'periodic', 'once') and not expense.start_month:
            issues.append(_('A start month is required for this pattern.'))
        if expense.pattern == 'periodic' and expense.interval_months < 1:
            issues.append(_('The interval in months is required for a periodic pattern.'))
        return issues

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _lf_check_action(self):
        self.ensure_one()
        self.review_id._lf_check_editable()
        self.company_id._lf_check_owner_or_md(self.owner_id)

    def action_refresh(self):
        self.ensure_one()
        self._lf_check_action()
        self.review_id._lf_refresh()
        return True

    def _lf_open_wizard(self, model, name, extra=None):
        self.ensure_one()
        self._lf_check_action()
        context = {'default_item_id': self.id}
        context.update(extra or {})
        return {
            'type': 'ir.actions.act_window', 'name': name, 'res_model': model,
            'view_mode': 'form', 'target': 'new', 'context': context,
        }

    def action_quote_confirm(self):
        return self._lf_open_wizard('linked.forecast.quote.action', _('Confirm quote'), {'default_action': 'confirm'})

    def action_quote_cancel(self):
        return self._lf_open_wizard('linked.forecast.quote.action', _('Cancel quote'), {'default_action': 'cancel'})

    def action_quote_extend(self):
        return self._lf_open_wizard('linked.forecast.quote.action', _('Extend quote'), {'default_action': 'extend'})

    def action_close_order(self):
        return self._lf_open_wizard('linked.forecast.close.order', _('Close order'))

    def action_quote_no_action(self):
        for item in self:
            item._lf_check_action()
            if item.kind != 'quote' or item.is_required:
                raise UserError(_('This quote requires a response.'))
            item.quote_response = 'no_action'
        return True

    def action_quote_include(self):
        """Include the quote in the budget on the director's instruction (QUO-09)."""
        for item in self:
            item._lf_check_action()
            if item.kind != 'quote':
                raise UserError(_('Only a quote can be included in the budget.'))
            item._lf_set_included(True)
        return True

    def action_quote_exclude(self):
        for item in self:
            item._lf_check_action()
            item._lf_set_included(False)
        return True

    def _lf_set_included(self, included):
        self.ensure_one()
        order = self.order_id.sudo()
        if order.lf_include_in_budget == included:
            return
        order.lf_include_in_budget = included
        self.env['linked.forecast.event']._lf_log(
            'quote_included' if included else 'quote_excluded', order, company=self.company_id,
            owner=self.owner_id, cycle=self.cycle_id)
        order._lf_note(
            _('Quote included in the budget forecast.') if included
            else _('Quote removed from the budget forecast.'), item=self)
        item = self.sudo()
        item.source_stamp = str(order.write_date)
        if included:
            item._lf_prefill()
        else:
            item.amount_ids.unlink()
        item._lf_recheck()

    def action_raise_invoice(self):
        """Open the standard Odoo invoicing function for the order (ORD-07)."""
        self.ensure_one()
        self._lf_check_action()
        action = self.env['ir.actions.act_window']._for_xml_id('sale.action_view_sale_advance_payment_inv')
        action['context'] = {'active_model': 'sale.order', 'active_ids': self.order_id.ids,
                             'active_id': self.order_id.id}
        return action

    def action_open_source(self):
        self.ensure_one()
        record = self.order_id or self.entry_id or self.expense_id
        return {
            'type': 'ir.actions.act_window', 'res_model': record._name, 'res_id': record.id,
            'view_mode': 'form', 'views': [(False, 'form')],
        }

    # Entries without a sales order (FCT-11) -----------------------------
    def _lf_close_entry(self, response, state, note=None):
        self.ensure_one()
        self._lf_check_action()
        if self.kind != 'entry':
            raise UserError(_('This action applies to an entry without a sales order.'))
        entry = self.entry_id.sudo()
        old = entry.state
        entry.state = state
        self.sudo().entry_response = response
        self.env['linked.forecast.event']._lf_log(
            'entry_%s' % state, entry, company=self.company_id, owner=self.owner_id,
            old=old, new=state, note=note, cycle=self.cycle_id)

    def action_entry_withdraw(self):
        for item in self:
            item._lf_close_entry('withdraw', 'withdrawn')
            item.sudo().amount_ids.unlink()
            item.sudo()._lf_recheck()
        return True

    def action_entry_billed(self):
        for item in self:
            item._lf_close_entry('billed', 'billed')
            item.sudo().amount_ids.unlink()
            item.sudo()._lf_recheck()
        return True

    def action_entry_link(self):
        """Move the forecast of an entry to a quote or order (FCT-11, D-22)."""
        self.ensure_one()
        self._lf_check_action()
        if self.kind != 'entry':
            raise UserError(_('This action applies to an entry without a sales order.'))
        order = self.link_order_id
        if not order:
            raise UserError(_('Select the quote or order to link.'))
        target = self.sudo().review_id.item_ids.filtered(lambda i: i.order_id == order)
        if not target:
            raise UserError(_(
                '%(order)s is not in the review of %(owner)s. An entry can be linked only to a quote '
                'or order of the same director.', order=order.sudo().name, owner=self.owner_id.name))
        Amount = self.env['linked.forecast.amount'].sudo()
        source = self.sudo()
        existing = {a.month: a for a in target.amount_ids if not a.milestone_id}
        for amount in source.amount_ids:
            if amount.month in existing:
                existing[amount.month].amount += amount.amount
            else:
                Amount.create({'item_id': target.id, 'month': amount.month, 'amount': amount.amount})
        if not target.assumption:
            target.assumption = source.assumption
        source.amount_ids.unlink()
        entry = source.entry_id
        entry.write({'state': 'linked', 'linked_order_id': order.id})
        source.entry_response = 'link'
        if target.kind == 'quote':
            target._lf_set_included(True)
        self.env['linked.forecast.event']._lf_log(
            'entry_linked', entry, company=self.company_id, owner=self.owner_id,
            new=order.sudo().name, cycle=self.cycle_id)
        order._lf_note(_('Forecast entry "%s" linked to this record; its amounts were moved here.', entry.name),
                       item=target)
        (source | target)._lf_recheck()
        return True

    # Entry aids (FCT-07) -------------------------------------------------
    def _lf_set_amounts(self, mapping, reset=False):
        self.ensure_one()
        self._lf_check_action()
        if self.kind == 'expense':
            raise UserError(_('Expense amounts follow the pattern of the line.'))
        Amount = self.env['linked.forecast.amount']
        month = self.review_id.month
        if any(m < month for m in mapping):
            raise UserError(_('No forecast month may be before %s.', month_label(month)))
        plain = {a.month: a for a in self.amount_ids if not a.milestone_id}
        if reset:
            for row_month, amount in plain.items():
                if row_month not in mapping and amount.amount:
                    amount.amount = 0.0
        for row_month, value in mapping.items():
            if row_month in plain:
                plain[row_month].amount = value
            else:
                Amount.create({'item_id': self.id, 'month': row_month, 'amount': value})
        return True

    def _lf_aid_months(self, through_year_end=False):
        self.ensure_one()
        start = month_start(self.aid_start or self.review_id.month)
        if through_year_end and self.aid_months < 1:
            return month_range(start, self._lf_fy_end())
        if self.aid_months < 1:
            raise UserError(_('Enter the number of months.'))
        return [add_months(start, i) for i in range(self.aid_months)]

    def _lf_aid_base(self):
        self.ensure_one()
        base = self.order_value if self.kind == 'quote' else self.remaining
        milestones = sum(a.amount for a in self.amount_ids if a.milestone_id)
        return max(base - milestones, 0.0)

    def action_aid_full(self):
        """Bill in full in one month."""
        self.ensure_one()
        start = month_start(self.aid_start or self.review_id.month)
        return self._lf_set_amounts({start: self._lf_aid_base()}, reset=True)

    def action_aid_instalments(self):
        """Equal monthly instalments; the last month absorbs rounding."""
        self.ensure_one()
        months = self._lf_aid_months()
        base = self._lf_aid_base()
        part = self.currency_id.round(base / len(months))
        mapping = dict.fromkeys(months, part)
        mapping[months[-1]] = self.currency_id.round(base - part * (len(months) - 1))
        return self._lf_set_amounts(mapping, reset=True)

    def action_aid_repeat(self):
        """Repeat a monthly amount; without a number of months, to the financial year end."""
        self.ensure_one()
        return self._lf_set_amounts(dict.fromkeys(self._lf_aid_months(through_year_end=True), self.aid_amount))

    def action_aid_quantity_rate(self):
        """Quantity x rate per month."""
        self.ensure_one()
        value = self.currency_id.round((self.aid_quantity or 0.0) * (self.aid_rate or 0.0))
        return self._lf_set_amounts(dict.fromkeys(self._lf_aid_months(through_year_end=True), value))

    def action_expense_accept(self):
        """Accept the proposal for several expense lines at once."""
        for item in self:
            if item.kind != 'expense':
                raise UserError(_('Accept applies to expense lines.'))
            item._lf_check_action()
            item.expense_response = 'accept'
        return True
