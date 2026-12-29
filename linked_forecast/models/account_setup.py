import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..services.dates import add_months

PL_TYPES = ('income', 'income_other', 'expense', 'expense_other', 'expense_depreciation', 'expense_direct_cost')
INCOME_TYPES = ('income', 'income_other')
# EXP-07: payroll accounts are proposed as restricted.
PAYROLL_PATTERN = re.compile(r'salar|payroll|wage|paye|\buif\b|\bsdl\b|\bfte\b|remuneration|bonus', re.IGNORECASE)
TRACKED = ('level', 'restricted', 'in_scope', 'owner_id', 'is_resale_income')


class LinkedForecastAccount(models.Model):
    """Set-up of an income or expense account per company (EXP-01, EXP-05, EXP-07)."""
    _name = 'linked.forecast.account'
    _description = 'Forecast Account Set-up'
    _order = 'code, id'
    _rec_name = 'account_id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    account_id = fields.Many2one(
        'account.account', required=True, index=True, check_company=True, ondelete='cascade',
        domain="[('account_type', 'in', ('income', 'income_other', 'expense', 'expense_other', "
               "'expense_depreciation', 'expense_direct_cost'))]")
    code = fields.Char(compute='_compute_code', store=True)
    account_type = fields.Selection(related='account_id.account_type')
    level = fields.Selection([('vendor', 'By vendor'), ('account', 'By account only')],
                             required=True, default='account')
    restricted = fields.Boolean(help='A restricted account can be owned only by a Managing Director.')
    in_scope = fields.Boolean(default=True, help='Forecast in the monthly review.')
    is_reviewed = fields.Boolean(
        string='Set Up', default=True,
        help='Unticked for accounts added by the app because they carry postings. '
             'They stay on the exception list until a Managing Director has set them up.')
    owner_id = fields.Many2one(
        'res.users', string='Assigned Director',
        help='Owner at account level. An assignment on an account and vendor takes precedence (EXP-06).')
    is_resale_income = fields.Boolean(
        string='Resale Income',
        help='Income that needs a matching cost of sales forecast (EXP-19).')
    expense_ids = fields.One2many('linked.forecast.expense', 'account_setup_id', string='Expense Lines')
    line_count = fields.Integer(compute='_compute_line_count')

    _company_account_unique = models.Constraint(
        'UNIQUE(company_id, account_id)', 'This account is already set up for the company.')

    @api.depends('account_id', 'company_id')
    def _compute_code(self):
        for setup in self:
            setup.code = setup.account_id.with_company(setup.company_id).code

    def _compute_line_count(self):
        for setup in self:
            setup.line_count = len(setup.expense_ids)

    @api.constrains('account_id')
    def _check_account_type(self):
        for setup in self:
            if setup.account_id.account_type not in PL_TYPES:
                raise ValidationError(_('Only income and expense accounts can be set up for forecasting.'))

    def _lf_check_restricted(self):
        """The owner of a restricted account must be a Managing Director (EXP-07).

        Checked on the server at every save, not only on the screen.
        """
        for setup in self.sudo():
            if not setup.restricted:
                continue
            owners = setup.owner_id | setup.expense_ids.assigned_owner_id
            for owner in owners:
                if not setup.company_id._lf_is_md(owner):
                    raise ValidationError(_(
                        'Account %(account)s is restricted and cannot be assigned to %(user)s, '
                        'who is not a Managing Director.',
                        account=setup.account_id.display_name, user=owner.name))

    @api.model_create_multi
    def create(self, vals_list):
        setups = super().create(vals_list)
        setups._lf_check_restricted()
        for setup in setups:
            self.env['linked.forecast.event']._lf_log('account_setup_created', setup, new=setup._lf_state_text())
        if not self.env.context.get('lf_skip_lines'):
            setups._lf_ensure_lines()
            # The new lines join the open review of their owner at once.
            self.env['linked.forecast.expense']._lf_refresh_owner_reviews(
                setups.company_id, setups.sudo().expense_ids.owner_id)
        return setups

    def write(self, vals):
        before = {setup.id: setup._lf_state_text() for setup in self} if set(vals) & set(TRACKED) else {}
        old_owners = self.sudo().expense_ids.owner_id
        if not self.env.su and 'is_reviewed' not in vals and set(vals) & set(TRACKED):
            vals = dict(vals, is_reviewed=True)
        result = super().write(vals)
        self._lf_check_restricted()
        for setup in self:
            if setup.id in before and before[setup.id] != setup._lf_state_text():
                self.env['linked.forecast.event']._lf_log(
                    'account_setup_changed', setup, old=before[setup.id], new=setup._lf_state_text())
        if set(vals) & {'level', 'in_scope', 'owner_id', 'restricted'}:
            self._lf_ensure_lines()
            self.env['linked.forecast.expense']._lf_refresh_owner_reviews(
                self.company_id, old_owners | self.sudo().expense_ids.owner_id)
        return result

    def unlink(self):
        if any(self.sudo().expense_ids):
            raise UserError(_('An account with expense lines cannot be removed. Take it out of scope instead.'))
        return super().unlink()

    def _lf_state_text(self):
        self.ensure_one()
        return 'level=%s; restricted=%s; in scope=%s; owner=%s; resale income=%s' % (
            self.level, self.restricted, self.in_scope, self.owner_id.name or '-', self.is_resale_income)

    def action_mark_reviewed(self):
        self.write({'is_reviewed': True})
        return True

    def action_open_lines(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Expense lines'),
            'res_model': 'linked.forecast.expense', 'view_mode': 'list,form',
            'domain': [('account_setup_id', '=', self.id)],
            'context': {'default_account_setup_id': self.id, 'active_test': False},
        }

    # ------------------------------------------------------------------
    # Lines per set-up (7.1, 7.4)
    # ------------------------------------------------------------------
    def _lf_ensure_lines(self, partners_by_setup=None):
        """Create the lines an in-scope account needs.

        By account only: one line. By vendor: one line per vendor with
        postings, and a "No vendor" line for postings without one (TD-04).
        """
        Expense = self.env['linked.forecast.expense'].sudo().with_context(active_test=False)
        for setup in self.sudo():
            lines = Expense.search([('account_setup_id', '=', setup.id)])
            account_line = lines.filtered(lambda l: not l.partner_id and not l.description and not l.is_no_vendor)
            if not setup.in_scope:
                continue
            if setup.level == 'account':
                (lines - account_line).filtered('active').write({'active': False})
                if account_line:
                    account_line.filtered(lambda l: not l.active).write({'active': True})
                else:
                    Expense.create({'account_setup_id': setup.id})
                continue
            account_line.filtered('active').write({'active': False})
            (lines - account_line).filtered(lambda l: not l.active).write({'active': True})
            wanted = (partners_by_setup or {}).get(setup.id)
            if wanted is None:
                wanted = setup._lf_posting_partners()
            known = set(lines.partner_id.ids)
            has_no_vendor = bool(lines.filtered('is_no_vendor'))
            values = []
            for partner_id in wanted:
                if partner_id and partner_id not in known:
                    values.append({'account_setup_id': setup.id, 'partner_id': partner_id})
                elif not partner_id and not has_no_vendor:
                    values.append({'account_setup_id': setup.id, 'is_no_vendor': True,
                                   'description': _('No vendor')})
                    has_no_vendor = True
            if values:
                Expense.create(values)

    def _lf_posting_partners(self):
        self.ensure_one()
        start, end = self.env['linked.forecast.account']._lf_window(self.company_id)
        groups = self.env['account.move.line'].sudo()._read_group([
            ('company_id', '=', self.company_id.id), ('parent_state', '=', 'posted'),
            ('account_id', '=', self.account_id.id), ('date', '>=', start), ('date', '<=', end),
        ], ['partner_id'])
        return [partner.id for [partner] in groups]

    @api.model
    def _lf_window(self, company, cycle=None):
        """First and last date of the postings considered for set-up and completeness."""
        cycle = cycle or self.env['linked.forecast.cycle'].sudo().search(
            [('company_id', '=', company.id), ('state', '=', 'open')], limit=1)
        if cycle:
            month, end = cycle.month, cycle.cutoff_date
        else:
            month = company._lf_today().replace(day=1)
            end = fields.Date.subtract(month, days=1)
        fy_from, _fy_to = company._lf_fiscal_year(month)
        return min(fy_from, add_months(month, -max(company.lf_average_months, 1))), end

    @api.model
    def _lf_sync_company(self, company, cycle):
        """Hourly: list new accounts for set-up and add missing lines (EXP-01, EXP-18)."""
        Setup = self.sudo().with_company(company)
        start, end = self._lf_window(company, cycle)
        groups = self.env['account.move.line'].sudo()._read_group([
            ('company_id', '=', company.id), ('parent_state', '=', 'posted'),
            ('account_id.account_type', 'in', PL_TYPES), ('date', '>=', start), ('date', '<=', end),
        ], ['account_id', 'partner_id'])
        partners_by_account = {}
        for account, partner in groups:
            partners_by_account.setdefault(account, []).append(partner.id)
        setups = {setup.account_id: setup for setup in Setup.search([('company_id', '=', company.id)])}
        new_values = []
        for account in partners_by_account:
            if account in setups:
                continue
            is_income = account.account_type in INCOME_TYPES
            new_values.append({
                'company_id': company.id,
                'account_id': account.id,
                'level': 'account',
                'in_scope': not is_income,
                'is_reviewed': False,
                'restricted': bool(PAYROLL_PATTERN.search(account.name or '')),
            })
        if new_values:
            for setup in Setup.with_context(lf_skip_lines=True).create(new_values):
                setups[setup.account_id] = setup
        in_scope = Setup.browse([s.id for s in setups.values() if s.in_scope])
        in_scope._lf_ensure_lines({
            setups[account].id: partner_ids for account, partner_ids in partners_by_account.items()})
        lines = self.env['linked.forecast.expense'].sudo().search([
            ('company_id', '=', company.id), ('account_setup_id.in_scope', '=', True)])
        lines._lf_refresh_actuals(cycle)
        return True
