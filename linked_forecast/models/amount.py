from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services.dates import month_label, month_start


class LinkedForecastAmount(models.Model):
    _name = 'linked.forecast.amount'
    _description = 'Forecast Monthly Amount'
    _order = 'month, id'

    item_id = fields.Many2one('linked.forecast.item', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='item_id.company_id', store=True, index=True)
    owner_id = fields.Many2one(related='item_id.owner_id', store=True, index=True)
    kind = fields.Selection(related='item_id.kind')
    currency_id = fields.Many2one(related='item_id.currency_id')
    month = fields.Date(required=True, help='Any day of the month; stored as the first day.')
    amount = fields.Monetary(help='Excluding VAT, in the currency of the item.')
    milestone_id = fields.Many2one('project.milestone', readonly=True, ondelete='cascade')
    milestone_date = fields.Date(
        string='Milestone Date',
        help='Date of the milestone in Odoo. A new date entered here updates the milestone (FCT-13).')

    _item_month_unique = models.UniqueIndex(
        '(item_id, month) WHERE milestone_id IS NULL', 'There is already an amount for this month.')

    @api.model
    def _lf_normalise(self, vals):
        if vals.get('month'):
            vals['month'] = month_start(fields.Date.to_date(vals['month']))
        return vals

    def _lf_check_user_change(self, items):
        """Rules for a change made by a user rather than by the app."""
        if self.env.su:
            return
        items.review_id._lf_check_editable()
        if any(item.kind == 'expense' for item in items):
            raise UserError(_('Expense amounts follow the pattern of the line. Change the pattern or add an override.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._lf_normalise(vals)
        items = self.env['linked.forecast.item'].browse([v['item_id'] for v in vals_list if v.get('item_id')])
        self._lf_check_user_change(items)
        if not self.env.su and any(v.get('milestone_id') for v in vals_list):
            raise UserError(_('Milestone rows are proposed by the app.'))
        amounts = super().create(vals_list)
        amounts._lf_check_months()
        if not self.env.su:
            amounts.item_id._lf_recheck()
        return amounts

    def write(self, vals):
        self._lf_normalise(vals)
        self._lf_check_user_change(self.item_id)
        new_date = False
        if not self.env.su:
            if 'milestone_id' in vals or 'item_id' in vals:
                raise UserError(_('This value is set by the app.'))
            if 'milestone_date' in vals:
                # FCT-13: the date entered updates the milestone in Odoo.
                new_date = fields.Date.to_date(vals['milestone_date'])
                if not new_date:
                    raise UserError(_('A milestone date cannot be cleared here.'))
                for amount in self:
                    if not amount.milestone_id:
                        raise UserError(_('Only a milestone row carries a milestone date.'))
                    amount.milestone_id._lf_set_deadline(new_date, amount.milestone_date, amount.item_id)
                target = max(month_start(new_date), self[:1].item_id.review_id.month)
                vals = dict(vals, month=target)
        result = super().write(vals)
        self._lf_check_months()
        if not self.env.su:
            self.item_id._lf_recheck()
        return result

    def unlink(self):
        items = self.item_id
        self._lf_check_user_change(items)
        if not self.env.su and any(amount.milestone_id for amount in self):
            raise UserError(_('A milestone row cannot be deleted; set its amount to zero instead.'))
        result = super().unlink()
        if not self.env.su:
            items.exists()._lf_recheck()
        return result

    def _lf_check_months(self):
        for amount in self:
            cycle_month = amount.item_id.review_id.month
            if cycle_month and amount.month < cycle_month:
                raise UserError(_('No forecast month may be before %s.', month_label(cycle_month)))
