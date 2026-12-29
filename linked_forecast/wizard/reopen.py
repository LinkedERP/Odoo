from odoo import fields, models


class LinkedForecastReopen(models.TransientModel):
    """Reopen a submitted review, with a reason (CYC-08)."""
    _name = 'linked.forecast.reopen'
    _description = 'Forecast: Reopen Review'

    review_id = fields.Many2one('linked.forecast.review', required=True, readonly=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.review_id._lf_reopen(self.reason)
        return {'type': 'ir.actions.act_window_close'}
