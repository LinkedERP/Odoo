from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_is_zero

from ..services import allocation, order_figures, rates
from ..services.dates import add_months, month_label, months_between
from .account_setup import INCOME_TYPES

SOURCE_TYPES = [('quote', 'Quote'), ('order', 'Sales order'), ('entry', 'No sales order'), ('expense', 'Expense')]


class LinkedForecastSubmission(models.Model):
    """Version of a submitted review: a fixed copy that budgets read (CYC-09, OUT-03)."""
    _name = 'linked.forecast.submission'
    _description = 'Forecast Submission'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    review_id = fields.Many2one('linked.forecast.review', required=True, index=True, readonly=True, ondelete='restrict')
    cycle_id = fields.Many2one(related='review_id.cycle_id', store=True, index=True)
    company_id = fields.Many2one(related='review_id.company_id', store=True, index=True)
    month = fields.Date(related='review_id.month', store=True)
    user_id = fields.Many2one(related='review_id.user_id', store=True, index=True, string='Director')
    version = fields.Integer(readonly=True)
    state = fields.Selection([('current', 'Current'), ('superseded', 'Superseded')],
                             default='current', required=True, readonly=True, index=True)
    submitted_by = fields.Many2one('res.users', readonly=True)
    submitted_on = fields.Datetime(readonly=True)
    is_late = fields.Boolean(string='Late', readonly=True)
    line_ids = fields.One2many('linked.forecast.submission.line', 'submission_id', string='Lines')
    currency_id = fields.Many2one(related='company_id.currency_id')
    total_income = fields.Monetary(readonly=True)
    total_expense = fields.Monetary(readonly=True)

    @api.depends('review_id.name', 'version')
    def _compute_name(self):
        for submission in self:
            submission.name = '%s v%s' % (submission.review_id.name or '', submission.version)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Submissions are written by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or set(vals) - {'state', 'total_income', 'total_expense'}:
            raise UserError(_('A submission cannot be changed.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('A submission cannot be deleted.'))

    # ------------------------------------------------------------------
    # Lines of an item: used by the submission and by the warnings
    # ------------------------------------------------------------------
    @api.model
    def _lf_item_lines(self, item, figures):
        """Forecast of one item, split by month, account and LOB (6.6).

        :return: list of dicts without exchange rate.
        """
        item = item.sudo()
        company = item.company_id
        base = {
            'owner_id': item.owner_id.id,
            'currency_id': item.currency_id.id or company.currency_id.id,
            'assumption': item.assumption,
        }
        lines = []
        amounts = defaultdict(float)
        for amount in item.amount_ids:
            amounts[amount.month] += amount.amount

        if item.kind in ('quote', 'order'):
            order = item.order_id
            if item.kind == 'quote':
                if not order.lf_include_in_budget or order.state not in ('draft', 'sent') \
                        or item.quote_response in ('confirm', 'cancel'):
                    return lines
            base.update(
                source_type=item.kind, order_id=order.id,
                partner_id=order.partner_id.commercial_partner_id.id,
                project_id=(order.project_id or order.order_line.project_id[:1]).id)
            groups = order_figures.groups_for_split(figures) if figures else []
            if not groups:
                groups = [{'key': (company.income_account_id.id, False, True), 'remaining': 0.0,
                           'order_value': 1.0, 'allows_excess': True}]
            for group in groups:
                if not group['key'][0]:
                    raise UserError(_(
                        'No income account is set on the items of %s. Complete the item or its category.',
                        order.name))
            if item.kind == 'order' and item.order_response == 'nil':
                account_id, lob_id, _excess = max(groups, key=lambda g: g['order_value'])['key']
                lines.append(dict(base, month=item.review_id.month, account_id=account_id,
                                  lob_id=lob_id, amount=0.0, is_nil=True))
                return lines
            keep_open = item.is_overbilled and item.overbilled_response == 'keep_open'
            split = allocation.allocate(
                groups, dict(amounts), all_groups_excess=keep_open,
                precision=item.currency_id.decimal_places)
            for (month, (account_id, lob_id, _excess)), value in sorted(
                    split.items(), key=lambda kv: (kv[0][0], kv[0][1][0] or 0, kv[0][1][1] or 0)):
                lines.append(dict(base, month=month, account_id=account_id, lob_id=lob_id, amount=value))
        elif item.kind == 'entry':
            if item.entry_response not in ('confirm', 'amend'):
                return lines
            entry = item.entry_id
            base.update(source_type='entry', entry_id=entry.id,
                        partner_id=entry.partner_id.commercial_partner_id.id)
            for month, value in sorted(amounts.items()):
                if not float_is_zero(value, precision_rounding=item.currency_id.rounding or 0.01):
                    lines.append(dict(base, month=month, account_id=entry.account_id.id,
                                      lob_id=entry.lob_id.id, amount=value))
        else:
            expense = item.expense_id
            base.update(source_type='expense', expense_id=expense.id, partner_id=expense.partner_id.id)
            default_text = expense.assumption
            if expense.pattern == 'average' and not (default_text or '').strip():
                months = max(company.lf_average_months, 1)
                default_text = _(
                    'Average of posted actuals, %(first)s to %(last)s.',
                    first=month_label(add_months(item.review_id.month, -months)),
                    last=month_label(add_months(item.review_id.month, -1)))
            overrides = {o.month: o.reason for o in expense.override_ids}
            for month, value in sorted(amounts.items()):
                text = default_text
                if month in overrides:
                    text = '%s %s' % (_('Single-month override: %s.', overrides[month]), default_text or '')
                # Every month is written, also zero: a confirmed nil (BUD-11).
                lines.append(dict(base, month=month, account_id=expense.account_id.id,
                                  lob_id=expense.lob_id.id, amount=value, assumption=(text or '').strip(),
                                  is_nil=float_is_zero(value, precision_rounding=item.currency_id.rounding or 0.01)))
        return lines

    @api.model
    def _lf_review_lines(self, review):
        review = review.sudo()
        orders = review.item_ids.filtered(lambda i: i.kind in ('quote', 'order')).order_id
        figures = order_figures.compute(self.env, orders, review.cycle_id.cutoff_date)
        lines = []
        for item in review.item_ids:
            lines += self._lf_item_lines(item, figures.get(item.order_id.id))
        return lines

    @api.model
    def _lf_cost_warnings(self, review):
        """Resale income on a LOB without cost of sales in the same quarter (EXP-19)."""
        review = review.sudo()
        company = review.company_id
        resale_accounts = set(self.env['linked.forecast.account'].sudo().search([
            ('company_id', '=', company.id), ('is_resale_income', '=', True)]).account_id.ids)
        if not resale_accounts or not review.month:
            return []
        fy_from, _fy_to = company._lf_fiscal_year(review.month)

        def quarter(month):
            index = months_between(fy_from, month) // 3
            return add_months(fy_from, index * 3)

        income = defaultdict(float)
        try:
            lines = self._lf_review_lines(review)
        except UserError:
            return []
        for line in lines:
            if line['account_id'] in resale_accounts and line['amount']:
                income[(line['lob_id'], quarter(line['month']))] += line['amount']
        if not income:
            return []
        cost = defaultdict(float)
        cost_amounts = self.env['linked.forecast.amount'].sudo().search([
            ('item_id.cycle_id', '=', review.cycle_id.id), ('item_id.kind', '=', 'expense'),
            ('item_id.expense_id.account_id.account_type', '=', 'expense_direct_cost')])
        for amount in cost_amounts:
            cost[(amount.item_id.expense_id.lob_id.id, quarter(amount.month))] += amount.amount
        Lob = self.env['account.analytic.account'].sudo()
        warnings = []
        for (lob_id, start), value in sorted(income.items(), key=lambda kv: (kv[0][1], kv[0][0] or 0)):
            if value and not cost.get((lob_id, start)):
                warnings.append(_(
                    'Resale income is forecast on LOB %(lob)s in the quarter from %(quarter)s, '
                    'but no cost of sales is forecast on that LOB in the same quarter.',
                    lob=Lob.browse(lob_id).name or _('(none)'), quarter=month_label(start)))
        return warnings

    # ------------------------------------------------------------------
    # Submission (8.1)
    # ------------------------------------------------------------------
    @api.model
    def _lf_submit(self, review):
        """Write the fixed copy of a review. Ownership was checked by the caller."""
        acting = self.env.user
        review = review.sudo()
        company = review.company_id
        items = review.item_ids
        items.filtered(lambda i: i.kind == 'expense')._lf_sync_expense_amounts()
        items._lf_recheck()
        outstanding = items.filtered(lambda i: not i.done)
        if outstanding:
            raise UserError(_('The review cannot be submitted. Outstanding items:') + '\n' + '\n'.join(
                '- %s: %s' % (item.name, (item.issues or '').replace('\n', ' ')) for item in outstanding))

        today = company._lf_today()
        now = fields.Datetime.now()
        lines = self._lf_review_lines(review)
        Currency = self.env['res.currency']
        rate_by_currency, missing = {}, set()
        for currency_id in {line['currency_id'] for line in lines}:
            currency = Currency.browse(currency_id)
            found = rates.strict_rate(self.env, currency, company, today)
            if found is None:
                missing.add(currency.name)
            else:
                rate_by_currency[currency_id] = found
        if missing:
            raise UserError(_(
                'No exchange rate exists on or before %(date)s for: %(currencies)s. The lines in these '
                'currencies are refused; a rate must be entered in Odoo first (EXP-16).',
                date=today, currencies=', '.join(sorted(missing))))

        # Elevated rights from here on: the caller has checked ownership, and
        # the fixed copy is written by the app only (Technical Design 5.1).
        Submission = self.sudo()
        previous = Submission.search([('review_id', '=', review.id), ('state', '=', 'current')])
        version = review.version + 1
        is_late = bool(review.date_due and today > review.date_due)
        submission = Submission.create({
            'review_id': review.id, 'version': version, 'submitted_by': acting.id,
            'submitted_on': now, 'is_late': is_late,
        })
        company_currency = company.currency_id
        total_income = total_expense = 0.0
        account_types = {}
        for line in lines:
            rate, rate_date = rate_by_currency[line['currency_id']]
            line.update(
                submission_id=submission.id, rate=rate, rate_date=rate_date, submitted_by=acting.id,
                amount_company=company_currency.round(line['amount'] * rate))
            account_id = line['account_id']
            if account_id not in account_types:
                account_types[account_id] = self.env['account.account'].sudo().browse(account_id).account_type
            if account_types[account_id] in INCOME_TYPES:
                total_income += line['amount_company']
            else:
                total_expense += line['amount_company']
        self.env['linked.forecast.submission.line'].sudo().create(lines)
        submission.write({'total_income': total_income, 'total_expense': total_expense})
        previous.write({'state': 'superseded'})
        review.write({
            'state': 'submitted', 'version': version, 'submitted_by': acting.id,
            'submitted_on': now, 'is_late': is_late,
        })
        self.env['linked.forecast.event']._lf_log(
            'review_submitted', review, owner=review.user_id, cycle=review.cycle_id,
            new='version %s' % version, note=_('Late') if is_late else False)
        submission._lf_post_notes(review)
        return submission

    def _lf_post_notes(self, review):
        """Readable internal note on every quote and order of the review (ODO-03)."""
        self.ensure_one()
        by_order = defaultdict(lambda: defaultdict(float))
        for line in self.line_ids:
            if line.order_id:
                by_order[line.order_id][line.month] += line.amount
        for item in review.item_ids.filtered(lambda i: i.order_id and (i.response_summary or i.order_id in by_order)):
            order = item.order_id
            currency = item.currency_id
            lines = [_('Response: %s', item.response_summary or '-')]
            months = by_order.get(order, {})
            if months:
                lines.append(_('Forecast: %s', '; '.join(
                    '%s %s' % (month_label(month), currency.format(value)) for month, value in sorted(months.items()))))
                lines.append(_('Total: %s', currency.format(sum(months.values()))))
            if item.reason_id:
                lines.append(_('Reason: %s', item.reason_id.name))
            for label, value in ((_('Assumption'), item.assumption), (_('Comment'), item.comment),
                                 (_('Reason to keep open'), item.overbilled_reason),
                                 (_('Delivered, not invoiced'), item.delivery_reason)):
                if value:
                    lines.append('%s: %s' % (label, value))
            if item.expected_month:
                lines.append(_('Expected invoice month: %s', month_label(item.expected_month)))
            order._lf_note(_('Forecast submitted, version %s.', self.version), item=item, lines=lines)


class LinkedForecastSubmissionLine(models.Model):
    """Fixed copy of each forecast amount, split by account and LOB (ODO-02)."""
    _name = 'linked.forecast.submission.line'
    _description = 'Forecast Submission Line'
    _order = 'month, id'

    submission_id = fields.Many2one('linked.forecast.submission', required=True, index=True, readonly=True, ondelete='restrict')
    state = fields.Selection(related='submission_id.state', store=True, index=True)
    cycle_id = fields.Many2one(related='submission_id.cycle_id', store=True, index=True)
    company_id = fields.Many2one(related='submission_id.company_id', store=True, index=True)
    version = fields.Integer(related='submission_id.version', store=True)
    source_type = fields.Selection(SOURCE_TYPES, required=True, readonly=True)
    order_id = fields.Many2one('sale.order', string='Quote or Order', readonly=True, index=True)
    entry_id = fields.Many2one('linked.forecast.entry', readonly=True, index=True)
    expense_id = fields.Many2one('linked.forecast.expense', string='Expense Line', readonly=True, index=True)
    month = fields.Date(required=True, readonly=True, index=True)
    account_id = fields.Many2one('account.account', required=True, readonly=True)
    kind = fields.Selection([('income', 'Income'), ('expense', 'Expense')], compute='_compute_kind', store=True)
    lob_id = fields.Many2one('account.analytic.account', string='LOB', readonly=True)
    partner_id = fields.Many2one('res.partner', readonly=True)
    project_id = fields.Many2one('project.project', readonly=True)
    amount = fields.Monetary(readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    rate = fields.Float(digits=(16, 6), readonly=True, aggregator=None,
                        help='Company currency per unit, at submission (BR-08).')
    rate_date = fields.Date(readonly=True)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    amount_company = fields.Monetary(string='Amount in Company Currency', currency_field='company_currency_id', readonly=True)
    result_company = fields.Monetary(
        string='Result', currency_field='company_currency_id', compute='_compute_kind', store=True,
        help='Income positive, expenses negative.')
    is_nil = fields.Boolean(string='Nil', readonly=True)
    assumption = fields.Text(readonly=True)
    owner_id = fields.Many2one('res.users', string='Director', readonly=True, index=True)
    submitted_by = fields.Many2one('res.users', readonly=True)

    @api.depends('account_id', 'amount_company')
    def _compute_kind(self):
        for line in self:
            income = line.account_id.sudo().account_type in INCOME_TYPES
            line.kind = 'income' if income else 'expense'
            line.result_company = line.amount_company if income else -line.amount_company

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Submission lines are written by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        raise UserError(_('A submission line cannot be changed.'))

    def unlink(self):
        raise UserError(_('A submission line cannot be deleted.'))
