from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services.dates import add_months, month_start


class LinkedForecastGenerateBudget(models.TransientModel):
    """Generate a budget version for one company and financial year (BUD-01, BUD-09)."""
    _name = 'linked.forecast.generate.budget'
    _description = 'Forecast: Generate Budget'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    cycle_id = fields.Many2one(
        'linked.forecast.cycle', required=True, domain="[('company_id', '=', company_id)]",
        compute='_compute_cycle', store=True, readonly=False, precompute=True)
    year_choice = fields.Selection([
        ('current', 'Financial year of the cycle'), ('next', 'Next financial year'),
    ], string='Financial Year', required=True, default='current')
    date_from = fields.Date(compute='_compute_dates')
    date_to = fields.Date(compute='_compute_dates')
    name = fields.Char(string='Version Name', help='Proposed under BR-17; it may be changed.')
    state = fields.Selection([('select', 'Select'), ('preview', 'Preview')], default='select', required=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    warnings = fields.Text(readonly=True)
    errors = fields.Text(readonly=True)
    previous_budget_id = fields.Many2one('linked.forecast.budget', string='Previous Version', readonly=True)
    total_income = fields.Monetary(readonly=True)
    total_expense = fields.Monetary(readonly=True)
    result = fields.Monetary(readonly=True)
    previous_result = fields.Monetary(readonly=True)
    line_ids = fields.One2many('linked.forecast.generate.budget.line', 'wizard_id', string='Preview')

    @api.depends('company_id')
    def _compute_cycle(self):
        for wizard in self:
            wizard.cycle_id = self.env['linked.forecast.cycle'].search(
                [('company_id', '=', wizard.company_id.id), ('state', '=', 'open')], limit=1)

    @api.depends('cycle_id', 'year_choice', 'company_id')
    def _compute_dates(self):
        for wizard in self:
            if not wizard.cycle_id or not wizard.company_id:
                wizard.date_from = wizard.date_to = False
                continue
            date_from, date_to = wizard.company_id._lf_fiscal_year(wizard.cycle_id.month)
            if wizard.year_choice == 'next':
                date_from, date_to = wizard.company_id._lf_fiscal_year(add_months(date_to, 1))
            wizard.date_from, wizard.date_to = date_from, date_to

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': _('Generate budget'),
        }

    def action_preview(self):
        """Totals by month and account, change from the previous version, and warnings."""
        self.ensure_one()
        company = self.company_id
        company._lf_check_md()
        Budget = self.env['linked.forecast.budget']
        data = Budget._lf_build(company, self.date_from, self.date_to, self.cycle_id)
        previous = Budget.sudo().search(
            [('company_id', '=', company.id), ('date_to', '=', self.date_to)], order='id desc', limit=1)
        current = defaultdict(float)
        for line in data['lines']:
            current[(month_start(line['date']), line['account_id'])] += line['amount']
        before = defaultdict(float)
        if previous:
            for account, month, amount in self.env['linked.forecast.budget.line'].sudo()._read_group(
                    [('budget_id', '=', previous.id)], ['account_id', 'date:month'], ['amount:sum']):
                before[(month_start(month), account.id)] += amount
        Account = self.env['account.account'].sudo()
        income_ids = set(Account.search([('account_type', 'in', ('income', 'income_other'))]).ids)
        total_income = -sum(v for (_m, a), v in current.items() if a in income_ids)
        total_expense = sum(v for (_m, a), v in current.items() if a not in income_ids)
        previous_result = -sum(before.values())
        self.line_ids.unlink()
        self.write({
            'state': 'preview',
            'name': (self.name or '').strip() or Budget._lf_propose_name(company, self.date_to, data['first_forecast']),
            'warnings': '\n'.join(data['warnings']) or False,
            'errors': '\n'.join(data['errors']) or False,
            'previous_budget_id': previous.id,
            'total_income': total_income, 'total_expense': total_expense,
            'result': total_income - total_expense, 'previous_result': previous_result,
            'line_ids': [(0, 0, {
                'month': month, 'account_id': account_id,
                'source': 'actual' if month < data['first_forecast'] else 'forecast',
                'amount': current.get((month, account_id), 0.0),
                'previous_amount': before.get((month, account_id), 0.0),
            }) for month, account_id in sorted(set(current) | set(before))],
        })
        return self._reopen()

    def action_back(self):
        self.ensure_one()
        self.line_ids.unlink()
        self.write({'state': 'select', 'name': False})
        return self._reopen()

    def action_generate(self):
        self.ensure_one()
        if self.errors:
            raise UserError(_('The budget cannot be generated:') + '\n' + self.errors)
        budget = self.env['linked.forecast.budget']._lf_generate(
            self.company_id, self.date_from, self.date_to, self.cycle_id, name=self.name)
        return {
            'type': 'ir.actions.act_window', 'res_model': 'linked.forecast.budget', 'res_id': budget.id,
            'view_mode': 'form', 'views': [(False, 'form')],
        }


class LinkedForecastGenerateBudgetLine(models.TransientModel):
    _name = 'linked.forecast.generate.budget.line'
    _description = 'Forecast: Budget Preview Line'
    _order = 'month, account_id'

    wizard_id = fields.Many2one('linked.forecast.generate.budget', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    month = fields.Date(readonly=True)
    account_id = fields.Many2one('account.account', readonly=True)
    source = fields.Selection([('actual', 'Actual'), ('forecast', 'Forecast')], readonly=True)
    amount = fields.Monetary(readonly=True)
    previous_amount = fields.Monetary(string='Previous Version', readonly=True)
    change = fields.Monetary(compute='_compute_change')

    @api.depends('amount', 'previous_amount')
    def _compute_change(self):
        for line in self:
            line.change = line.amount - line.previous_amount
