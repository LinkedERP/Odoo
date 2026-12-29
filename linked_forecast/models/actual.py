from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

USER_FIELDS = {'exclude_month', 'excluded_amount', 'exclusion_reason'}


class LinkedForecastActual(models.Model):
    """Monthly actual behind an expense line, with exclusions from the average (EXP-09, EXP-10)."""
    _name = 'linked.forecast.actual'
    _description = 'Forecast Expense Actual'
    _order = 'month desc'

    expense_id = fields.Many2one('linked.forecast.expense', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='expense_id.company_id', store=True, index=True)
    owner_id = fields.Many2one(related='expense_id.owner_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    month = fields.Date(required=True, readonly=True)
    amount = fields.Monetary(readonly=True, help='Posted journal items of the month, in company currency.')
    in_window = fields.Boolean(string='In the Average', readonly=True,
                               help='One of the closed months behind the average.')
    exclude_month = fields.Boolean(string='Exclude Month')
    excluded_amount = fields.Monetary(string='Excluded Part')
    exclusion_reason = fields.Char(string='Reason for Exclusion')

    _expense_month_unique = models.Constraint(
        'UNIQUE(expense_id, month)', 'There is already an actual for this line and month.')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Actuals are read from the general ledger by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        user_change = not self.env.su
        if user_change:
            if set(vals) - USER_FIELDS:
                raise AccessError(_('Actuals are read from the general ledger and cannot be changed.'))
            for actual in self:
                actual.company_id._lf_check_owner_or_md(actual.owner_id)
            self.expense_id._lf_check_editable()
        before = {a.id: (a.exclude_month, a.excluded_amount, a.exclusion_reason) for a in self}
        result = super().write(vals)
        if set(vals) & USER_FIELDS:
            for actual in self:
                if (actual.exclude_month or actual.excluded_amount) and not (actual.exclusion_reason or '').strip():
                    raise UserError(_('A reason is required to exclude a month or an amount from the average.'))
                after = (actual.exclude_month, actual.excluded_amount, actual.exclusion_reason)
                if before[actual.id] != after:
                    self.env['linked.forecast.event']._lf_log(
                        'actual_exclusion', actual.expense_id, owner=actual.owner_id,
                        old='month=%s; part=%s; reason=%s' % before[actual.id],
                        new='month=%s; part=%s; reason=%s' % after,
                        note=fields.Date.to_string(actual.month))
            self.expense_id._lf_after_change(amended=False)
        return result

    def unlink(self):
        if not self.env.su:
            raise AccessError(_('Actuals cannot be deleted.'))
        return super().unlink()
