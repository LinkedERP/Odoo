from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services import patterns
from ..services.dates import add_months, month_label, month_range, month_start
from .account_setup import INCOME_TYPES

# Fields that define the forecast of a line; changes are logged (ODO-09).
FORECAST_FIELDS = ('pattern', 'amount', 'quantity', 'rate', 'quantity_step', 'start_month',
                   'interval_months', 'currency_id', 'assumption', 'lob_id')
# Fields the owner of a line may change. A Managing Director may change all.
OWNER_FIELDS = set(FORECAST_FIELDS) | {'partner_id', 'description'}


class LinkedForecastExpense(models.Model):
    """Expense line: an account, or an account and vendor, with its pattern (EXP-02, EXP-03, EXP-11)."""
    _name = 'linked.forecast.expense'
    _description = 'Forecast Expense Line'
    _order = 'code, name, id'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    active = fields.Boolean(default=True)
    account_setup_id = fields.Many2one('linked.forecast.account', string='Account Set-up', required=True,
                                       index=True, ondelete='restrict')
    company_id = fields.Many2one(related='account_setup_id.company_id', store=True, index=True)
    account_id = fields.Many2one(related='account_setup_id.account_id', store=True, index=True)
    code = fields.Char(related='account_setup_id.code', store=True)
    level = fields.Selection(related='account_setup_id.level')
    restricted = fields.Boolean(related='account_setup_id.restricted')
    partner_id = fields.Many2one('res.partner', string='Vendor', index=True)
    description = fields.Char(help='Used while the vendor is not yet known (EXP-15).')
    is_no_vendor = fields.Boolean(readonly=True, help='Collects postings without a vendor on a vendor-level account (TD-04).')
    assigned_owner_id = fields.Many2one('res.users', string='Assigned Director',
                                        help='Assignment at account and vendor level (EXP-05).')
    owner_id = fields.Many2one('res.users', string='Owner', compute='_compute_owner', store=True, index=True)
    lob_plan_id = fields.Many2one(related='company_id.lf_lob_plan_id')
    lob_id = fields.Many2one('account.analytic.account', string='LOB',
                             domain="[('plan_id', 'child_of', lob_plan_id), ('company_id', 'in', (False, company_id))]")
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    currency_id = fields.Many2one('res.currency', help="Vendor's currency; the Odoo rate is applied at submission (EXP-16).")
    pattern = fields.Selection(patterns.PATTERNS, required=True, default='average')
    amount = fields.Float(digits=(16, 2))
    quantity = fields.Float(digits=(16, 4))
    rate = fields.Float(digits=(16, 4))
    quantity_step = fields.Float(string='Quantity Added per Month', digits=(16, 4))
    start_month = fields.Date()
    interval_months = fields.Integer(string='Every (Months)', help='3 for quarterly, 12 for annual.')
    assumption = fields.Text()
    confirmed = fields.Boolean(default=True, help='False after the first import, until the owner confirms the line.')
    imported = fields.Boolean(readonly=True)
    override_ids = fields.One2many('linked.forecast.expense.override', 'expense_id', string='Single-Month Overrides')
    actual_ids = fields.One2many('linked.forecast.actual', 'expense_id', string='Actuals')
    recent_actual_ids = fields.One2many('linked.forecast.actual', 'expense_id', string='Recent Actuals',
                                        domain=[('in_window', '=', True)])
    average = fields.Float(compute='_compute_average', store=True, digits=(16, 2),
                           help='Average of recent actuals in company currency (BR-11).')
    average_missing = fields.Boolean(compute='_compute_average', store=True)
    item_ids = fields.One2many('linked.forecast.item', 'expense_id', string='Forecast Items')

    _line_unique = models.UniqueIndex(
        "(account_setup_id, COALESCE(partner_id, 0), COALESCE(description, ''))",
        'There is already a line for this account and vendor.')

    @api.depends('account_setup_id.code', 'account_id.name', 'partner_id.name', 'description')
    def _compute_name(self):
        for line in self:
            account = line.account_id.sudo()
            label = '%s %s' % (line.account_setup_id.sudo().code or '', account.name or '')
            suffix = line.partner_id.sudo().name or line.description
            line.name = ('%s / %s' % (label, suffix) if suffix else label).strip()

    @api.depends('assigned_owner_id', 'account_setup_id.owner_id', 'company_id.lf_default_md_id')
    def _compute_owner(self):
        for line in self:
            line.owner_id = (line.assigned_owner_id or line.account_setup_id.sudo().owner_id
                             or line.company_id.sudo().lf_default_md_id)

    @api.depends('actual_ids.amount', 'actual_ids.in_window', 'actual_ids.exclude_month',
                 'actual_ids.excluded_amount', 'company_id.lf_average_months')
    def _compute_average(self):
        for line in self:
            months = max(line.company_id.sudo().lf_average_months, 1)
            window = line.actual_ids.filtered('in_window')
            data = [(a.amount, a.exclude_month, a.excluded_amount) for a in window]
            # Months without postings count as nil (BR-11).
            data += [(0.0, False, 0.0)] * max(0, months - len(data))
            result = patterns.average(data)
            line.average_missing = result is None
            line.average = line.company_id.currency_id.round(result or 0.0)

    # ------------------------------------------------------------------
    # Pattern result (7.3)
    # ------------------------------------------------------------------
    @api.constrains('lob_id')
    def _check_lob(self):
        for line in self:
            line.company_id._lf_check_lob(line.lob_id)

    def _lf_forecast_currency(self):
        self.ensure_one()
        if self.pattern == 'average':
            return self.company_id.currency_id
        return self.currency_id or self.company_id.currency_id

    def _lf_month_amount(self, month, cycle_month=None):
        """Amount of a month: the override if there is one, else the pattern (BR-12)."""
        self.ensure_one()
        override = self.override_ids.filtered(lambda o: o.month == month)[:1]
        if override:
            return override.amount
        return patterns.pattern_amount(
            self.pattern, month, average_amount=self.average, amount=self.amount,
            quantity=self.quantity, rate=self.rate, quantity_step=self.quantity_step,
            start_month=self.start_month and month_start(self.start_month),
            interval_months=self.interval_months)

    # ------------------------------------------------------------------
    # Create and write
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('start_month'):
                vals['start_month'] = month_start(fields.Date.to_date(vals['start_month']))
        lines = super().create(vals_list)
        if not self.env.su:
            for company in lines.company_id:
                company._lf_check_md()
        lines.account_setup_id._lf_check_restricted()
        for line in lines:
            values = {}
            if not line.currency_id:
                values['currency_id'] = line.company_id.currency_id.id
            if not line.lob_id:
                values['lob_id'] = line._lf_propose_lob().id
            if values:
                super(LinkedForecastExpense, line).write(values)
            self.env['linked.forecast.event']._lf_log(
                'expense_line_created', line, owner=line.owner_id, new=line._lf_state_text())
        if not self.env.su:
            self._lf_refresh_owner_reviews(lines.company_id, lines.owner_id)
        return lines

    def write(self, vals):
        if vals.get('start_month'):
            vals['start_month'] = month_start(fields.Date.to_date(vals['start_month']))
        user_change = not self.env.su
        forecast_change = bool(set(vals) & set(FORECAST_FIELDS))
        if user_change:
            for line in self:
                company = line.company_id
                company._lf_check_owner_or_md(line.owner_id)
                if not company._lf_is_md() and set(vals) - OWNER_FIELDS:
                    raise AccessError(_('Only a Managing Director may change these fields: %s',
                                        ', '.join(sorted(set(vals) - OWNER_FIELDS))))
            if forecast_change:
                self._lf_check_editable()
        before = {line.id: line._lf_state_text() for line in self}
        old_owners = self.owner_id
        result = super().write(vals)
        if 'assigned_owner_id' in vals:
            self.account_setup_id._lf_check_restricted()
        for line in self:
            after = line._lf_state_text()
            if before[line.id] != after:
                self.env['linked.forecast.event']._lf_log(
                    'expense_assignment_changed' if set(vals) & {'assigned_owner_id'} else 'expense_line_changed',
                    line, owner=line.owner_id, old=before[line.id], new=after)
            if user_change and line.pattern != 'average' and not (line.assumption or '').strip():
                raise UserError(_(
                    'A written assumption is required for any basis other than the average (EXP-14): %s',
                    line.name))
        if forecast_change or 'active' in vals:
            self._lf_after_change(amended=user_change and forecast_change)
        if set(vals) & {'assigned_owner_id', 'active'}:
            self._lf_refresh_owner_reviews(self.company_id, old_owners | self.owner_id)
        return result

    def unlink(self):
        if any(self.sudo().item_ids) or any(self.sudo().mapped('actual_ids')):
            raise UserError(_('An expense line with history cannot be deleted. Archive it instead.'))
        return super().unlink()

    def _lf_state_text(self):
        self.ensure_one()
        line = self.sudo()
        return ('pattern=%s; amount=%s; quantity=%s; rate=%s; step=%s; start=%s; interval=%s; '
                'currency=%s; LOB=%s; owner=%s; active=%s; assumption=%s') % (
            line.pattern, line.amount, line.quantity, line.rate, line.quantity_step,
            line.start_month or '-', line.interval_months, line.currency_id.name or '-',
            line.lob_id.name or '-', line.owner_id.name or '-', line.active, line.assumption or '-')

    def _lf_open_reviews(self):
        return self.env['linked.forecast.review'].sudo().search([
            ('user_id', 'in', self.owner_id.ids), ('company_id', 'in', self.company_id.ids),
            ('cycle_id.state', '=', 'open')])

    def _lf_check_editable(self):
        """A line cannot change while the review of its owner is submitted (CYC-08)."""
        for line in self:
            self.env['linked.forecast.review'].sudo().search([
                ('user_id', '=', line.owner_id.id), ('company_id', '=', line.company_id.id),
                ('cycle_id.state', '=', 'open')])._lf_check_editable()

    def _lf_after_change(self, amended=False):
        """Bring the open items of the lines in line with the new pattern."""
        items = self.sudo().item_ids.filtered(
            lambda i: i.review_id.state != 'submitted' and i.cycle_id.state == 'open')
        if amended:
            items.filtered(lambda i: i.expense_response == 'accept').write({'expense_response': 'amend'})
        items._lf_sync_expense_amounts()
        items._lf_recheck()

    @api.model
    def _lf_refresh_owner_reviews(self, companies, owners):
        reviews = self.env['linked.forecast.review'].sudo().search([
            ('company_id', 'in', companies.ids), ('cycle_id.state', '=', 'open'),
            ('state', '!=', 'submitted')])
        existing = reviews.user_id
        Review = self.env['linked.forecast.review'].sudo()
        for company in companies:
            cycle = self.env['linked.forecast.cycle'].sudo().search(
                [('company_id', '=', company.id), ('state', '=', 'open')], limit=1)
            if not cycle:
                continue
            for owner in owners - existing:
                if owner and company in owner.company_ids and not Review.search_count(
                        [('cycle_id', '=', cycle.id), ('user_id', '=', owner.id)]):
                    reviews |= Review.create({'cycle_id': cycle.id, 'user_id': owner.id})
        reviews.filtered(lambda r: r.user_id in owners)._lf_refresh()

    # ------------------------------------------------------------------
    # Actuals (7.1, BR-13) and LOB proposal (BR-14)
    # ------------------------------------------------------------------
    def _lf_actual_domain(self, start, end):
        self.ensure_one()
        domain = [
            ('company_id', '=', self.company_id.id), ('parent_state', '=', 'posted'),
            ('account_id', '=', self.account_id.id), ('date', '>=', start), ('date', '<=', end),
        ]
        if self.account_setup_id.level == 'vendor':
            domain.append(('partner_id', '=', self.partner_id.id or False))
        return domain

    def _lf_refresh_actuals(self, cycle):
        """Read posted actuals with elevated rights; the caller has checked ownership (5.1)."""
        if not self or not cycle:
            return
        Actual = self.env['linked.forecast.actual'].sudo()
        MoveLine = self.env['account.move.line'].sudo()
        company = cycle.company_id
        months = max(company.lf_average_months, 1)
        window = set(month_range(add_months(cycle.month, -months), add_months(cycle.month, -1)))
        fy_from, _fy_to = company._lf_fiscal_year(cycle.month)
        start = min(fy_from, min(window))
        end = cycle.cutoff_date
        lines = self.sudo().filtered(lambda l: l.company_id == company)
        totals = defaultdict(float)
        if start <= end:
            groups = MoveLine._read_group([
                ('company_id', '=', company.id), ('parent_state', '=', 'posted'),
                ('account_id', 'in', lines.account_id.ids), ('date', '>=', start), ('date', '<=', end),
            ], ['account_id', 'partner_id', 'date:month'], ['balance:sum'])
            for account, partner, month, balance in groups:
                totals[(account.id, partner.id, month_start(month))] += balance
        for line in lines:
            sign = -1.0 if line.account_id.account_type in INCOME_TYPES else 1.0
            by_month = defaultdict(float)
            if line.description and not line.is_no_vendor and not line.partner_id:
                pass  # vendor not yet known: no actuals
            else:
                for (account_id, partner_id, month), balance in totals.items():
                    if account_id != line.account_id.id:
                        continue
                    if line.account_setup_id.level == 'vendor' and partner_id != (line.partner_id.id or False):
                        continue
                    by_month[month] += sign * balance
            existing = {actual.month: actual for actual in line.actual_ids}
            create_values = []
            for month in sorted(set(by_month) | window | set(existing)):
                amount = company.currency_id.round(by_month.get(month, 0.0))
                actual = existing.get(month)
                if actual:
                    values = {}
                    if company.currency_id.compare_amounts(actual.amount, amount):
                        values['amount'] = amount
                    if actual.in_window != (month in window):
                        values['in_window'] = month in window
                    if values:
                        actual.write(values)
                elif amount or month in window:
                    create_values.append({'expense_id': line.id, 'month': month, 'amount': amount,
                                          'in_window': month in window})
            if create_values:
                Actual.create(create_values)

    def _lf_propose_lob(self):
        """LOB used most, by value, on the postings of the line; otherwise General (BR-14)."""
        self.ensure_one()
        line = self.sudo()
        company = line.company_id
        plan = company.lf_lob_plan_id
        default = company.lf_default_lob_id
        if not plan:
            return default
        lob_ids = set(self.env['account.analytic.account'].sudo().search([('plan_id', 'child_of', plan.id)]).ids)
        start, end = self.env['linked.forecast.account']._lf_window(company)
        totals = defaultdict(float)
        move_lines = self.env['account.move.line'].sudo().search(
            line._lf_actual_domain(start, end) + [('analytic_distribution', '!=', False)])
        for move_line in move_lines:
            for key, percentage in (move_line.analytic_distribution or {}).items():
                for account_id in (int(part) for part in str(key).split(',') if part):
                    if account_id in lob_ids:
                        totals[account_id] += abs(move_line.balance) * (percentage or 0.0) / 100.0
        if not totals:
            return default
        return self.env['account.analytic.account'].browse(max(totals, key=lambda k: totals[k]))

    def action_open_item(self):
        self.ensure_one()
        item = self.env['linked.forecast.item'].search([
            ('expense_id', '=', self.id), ('cycle_id.state', '=', 'open')], limit=1)
        if not item:
            raise UserError(_('This line is not in an open forecast review.'))
        return item._lf_form_action()


class LinkedForecastExpenseOverride(models.Model):
    """Changed amount for a single month; the rest of the pattern is unchanged (EXP-13)."""
    _name = 'linked.forecast.expense.override'
    _description = 'Forecast Expense Single-Month Override'
    _order = 'month'

    expense_id = fields.Many2one('linked.forecast.expense', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='expense_id.company_id', store=True, index=True)
    owner_id = fields.Many2one(related='expense_id.owner_id', store=True, index=True)
    month = fields.Date(required=True)
    amount = fields.Float(required=True, digits=(16, 2))
    reason = fields.Char(string='Assumption', required=True)

    _expense_month_unique = models.Constraint(
        'UNIQUE(expense_id, month)', 'There is already an override for this month.')

    def _lf_log(self, action, old=None, new=None):
        for override in self:
            self.env['linked.forecast.event']._lf_log(
                action, override.expense_id, owner=override.expense_id.owner_id,
                old=old, new=new, note=month_label(override.month))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('month'):
                vals['month'] = month_start(fields.Date.to_date(vals['month']))
        overrides = super().create(vals_list)
        if not self.env.su:
            for override in overrides:
                override.company_id._lf_check_owner_or_md(override.owner_id)
            overrides.expense_id._lf_check_editable()
        for override in overrides:
            override._lf_log('expense_override_added', new='%s (%s)' % (override.amount, override.reason))
        overrides.expense_id._lf_after_change(amended=not self.env.su)
        return overrides

    def write(self, vals):
        if vals.get('month'):
            vals['month'] = month_start(fields.Date.to_date(vals['month']))
        if not self.env.su:
            if 'expense_id' in vals:
                raise UserError(_('An override cannot be moved to another line.'))
            for override in self:
                override.company_id._lf_check_owner_or_md(override.owner_id)
            self.expense_id._lf_check_editable()
        before = {o.id: '%s (%s)' % (o.amount, o.reason) for o in self}
        result = super().write(vals)
        for override in self:
            override._lf_log('expense_override_changed', old=before[override.id],
                             new='%s (%s)' % (override.amount, override.reason))
        self.expense_id._lf_after_change(amended=not self.env.su)
        return result

    def unlink(self):
        expenses = self.expense_id
        if not self.env.su:
            for override in self:
                override.company_id._lf_check_owner_or_md(override.owner_id)
            expenses._lf_check_editable()
        for override in self:
            override._lf_log('expense_override_removed', old='%s (%s)' % (override.amount, override.reason))
        result = super().unlink()
        expenses._lf_after_change(amended=not self.env.su)
        return result
