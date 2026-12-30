from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services.dates import add_months


# Fields that may mark a sales order as Completed. Also set on the settings screen:
# a related field does not take over the restriction of the field it relates to.
COMPLETED_FIELD_DOMAIN = "[('model', '=', 'sale.order'), ('ttype', 'in', ('boolean', 'selection')), ('store', '=', True)]"


class ResCompany(models.Model):
    _inherit = 'res.company'

    lf_enabled = fields.Boolean(
        string='Use Forecasting',
        help='A monthly review cycle is opened for this company.')
    lf_completed_field_id = fields.Many2one(
        'ir.model.fields', string='Completed Field', ondelete='set null',
        domain=COMPLETED_FIELD_DOMAIN,
        help='Existing field on the sales order that marks an order as Completed.')
    lf_completed_field_type = fields.Selection(
        related='lf_completed_field_id.ttype', string='Completed Field Type')
    lf_completed_value = fields.Char(
        string='Completed Value',
        help='For a selection field: the technical value that means Completed.')
    lf_lob_plan_id = fields.Many2one(
        'account.analytic.plan', string='Line of Business Plan',
        help='Analytic plan that holds the lines of business.')
    lf_default_lob_id = fields.Many2one(
        'account.analytic.account', string='General LOB',
        help='Proposed on an expense line when recent actuals carry no LOB (BR-14).')
    lf_default_md_id = fields.Many2one(
        'res.users', string='Default Managing Director',
        help='Receives expense lines that are not assigned to a director.')
    lf_average_months = fields.Integer(
        string='Months in the Average', default=3,
        help='Number of closed months in the average of recent actuals (BR-11).')
    lf_exchange_tolerance = fields.Float(
        string='Exchange Difference Tolerance (%)', default=1.0, digits=(5, 2),
        help='An order line that is invoiced in full by quantity, with an invoice in another currency '
             'than the order, can show a small value that will never be invoiced. Up to this percentage '
             'of the line value it is treated as an exchange difference and not as remaining value. '
             'Zero switches the tolerance off.')
    lf_import_done = fields.Boolean(string='First Import Done', readonly=True, copy=False)
    lf_new_year_open_to = fields.Date(
        string='New-Year Forecasting Opened To',
        help='Last day of the next financial year, once the Managing Director has opened it (CYC-10).')

    _lf_average_months_positive = models.Constraint(
        'CHECK(lf_average_months > 0)',
        'The number of months in the average must be at least one.',
    )

    @api.constrains('lf_completed_field_id')
    def _check_lf_completed_field(self):
        for company in self:
            field = company.lf_completed_field_id
            if field and (field.model != 'sale.order' or field.ttype not in ('boolean', 'selection')
                          or not field.store):
                raise ValidationError(_(
                    'The completed field must be a stored tick box or selection field of the sales order; '
                    '%(field)s of %(model)s is not.', field=field.field_description, model=field.model))

    @api.constrains('lf_exchange_tolerance')
    def _check_lf_exchange_tolerance(self):
        for company in self:
            if not 0.0 <= company.lf_exchange_tolerance <= 5.0:
                raise ValidationError(_('The exchange difference tolerance must be between 0 and 5 per cent.'))

    @api.constrains('lf_default_lob_id', 'lf_lob_plan_id')
    def _check_lf_default_lob(self):
        for company in self:
            company._lf_check_lob(company.lf_default_lob_id)

    # ------------------------------------------------------------------
    # Access helpers (Technical Design 5)
    # ------------------------------------------------------------------
    def _lf_is_md(self, user=None):
        """True if the user is a Managing Director of this company."""
        self.ensure_one()
        user = user or self.env.user
        return user.has_group('linked_forecast.group_forecast_md') and self in user.company_ids

    def _lf_check_lob(self, lobs):
        """A LOB is an analytic account of the Line of Business plan of the company (BR-14)."""
        self.ensure_one()
        plan = self.sudo().lf_lob_plan_id
        if not plan or not lobs:
            return
        allowed = self.env['account.analytic.plan'].sudo().search([('id', 'child_of', plan.id)])
        wrong = lobs.sudo().filtered(lambda lob: lob.plan_id not in allowed)
        if wrong:
            raise ValidationError(_(
                '%(lob)s is not a line of business: it does not belong to the plan %(plan)s.',
                lob=', '.join(wrong.mapped('name')), plan=plan.name))
        foreign = lobs.sudo().filtered(lambda lob: lob.company_id and lob.company_id != self)
        if foreign:
            raise ValidationError(_(
                '%(lob)s belongs to another company than %(company)s.',
                lob=', '.join(foreign.mapped('name')), company=self.name))

    def _lf_check_md(self):
        self.ensure_one()
        if not self.env.su and not self._lf_is_md():
            raise AccessError(_('Only a Managing Director of %s may do this.', self.name))

    def _lf_check_owner_or_md(self, owner):
        """Check made before every function that uses elevated rights."""
        self.ensure_one()
        if self.env.su:
            return
        if owner and owner == self.env.user and self in self.env.user.company_ids:
            return
        if self._lf_is_md():
            return
        raise AccessError(_('This record belongs to another director.'))

    # ------------------------------------------------------------------
    # Dates
    # ------------------------------------------------------------------
    def _lf_today(self, now=None):
        """Current date in the time zone of the company's working calendar (NFR-07)."""
        self.ensure_one()
        import pytz
        now = now or fields.Datetime.now()
        tz_name = self.resource_calendar_id.tz or self.partner_id.tz or 'UTC'
        return pytz.utc.localize(now).astimezone(pytz.timezone(tz_name)).date()

    def _lf_fiscal_year(self, day):
        self.ensure_one()
        # Odoo Enterprise reads the financial year from records (account.fiscal.year)
        # that only accounting users may access. A director without accounting
        # rights needs the dates as well, so they are read with elevated rights.
        dates = self.sudo().compute_fiscalyear_dates(day)
        return dates['date_from'], dates['date_to']

    def _lf_expense_horizon(self, month):
        """Last month to forecast for expense lines (BR-07, CYC-10)."""
        self.ensure_one()
        _date_from, date_to = self._lf_fiscal_year(month)
        if self.lf_new_year_open_to and self.lf_new_year_open_to > date_to:
            return self.lf_new_year_open_to
        return date_to

    def action_lf_open_new_year(self):
        """Open forecasting for the next financial year (CYC-10)."""
        for company in self:
            company._lf_check_md()
            today = company._lf_today()
            _date_from, date_to = company._lf_fiscal_year(today)
            _next_from, next_to = company._lf_fiscal_year(add_months(date_to, 1))
            if company.lf_new_year_open_to and company.lf_new_year_open_to >= next_to:
                raise UserError(_('Forecasting is already open to %s.', company.lf_new_year_open_to))
            old = company.lf_new_year_open_to
            company.sudo().lf_new_year_open_to = next_to
            self.env['linked.forecast.event']._lf_log(
                'new_year_opened', company, company=company, old=old, new=next_to)
            reviews = self.env['linked.forecast.review'].sudo().search([
                ('company_id', '=', company.id), ('cycle_id.state', '=', 'open'),
                ('state', '!=', 'submitted')])
            reviews._lf_refresh()
        return True
