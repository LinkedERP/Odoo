from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


class LinkedForecastEvent(models.Model):
    """Audit record. Nobody can change or delete it through the app (10.1)."""
    _name = 'linked.forecast.event'
    _description = 'Forecast Audit Event'
    _order = 'id desc'
    _rec_name = 'action'

    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    user_id = fields.Many2one('res.users', string='Acting User', required=True, readonly=True)
    owner_id = fields.Many2one('res.users', string='On Behalf Of', readonly=True)
    action = fields.Char(string='Action Code', required=True, readonly=True, index=True)
    action_label = fields.Char(string='Action', compute='_compute_action_label')
    res_model = fields.Char(string='Model', readonly=True, index=True)
    res_id = fields.Many2oneReference(string='Record ID', model_field='res_model', readonly=True, index=True)
    res_name = fields.Char(string='Record', readonly=True)
    old_value = fields.Text(readonly=True)
    new_value = fields.Text(readonly=True)
    note = fields.Text(readonly=True)
    cycle_id = fields.Many2one('linked.forecast.cycle', readonly=True, ondelete='set null')

    @api.depends('action')
    def _compute_action_label(self):
        for event in self:
            event.action_label = (event.action or '').replace('_', ' ').capitalize()

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Audit events are written by the app only.'))
        return super().create(vals_list)

    def write(self, vals):
        raise UserError(_('Audit events cannot be changed.'))

    def unlink(self):
        raise UserError(_('Audit events cannot be deleted.'))

    @api.model
    def _lf_log(self, action, record=None, *, company=None, owner=None, old=None, new=None,
                note=None, cycle=None):
        """Write one event with the acting user and the owner concerned."""
        if company is None and record is not None and 'company_id' in record._fields:
            company = record.company_id
        company = company or self.env.company
        acting = self.env.user
        values = {
            'company_id': company.id,
            'user_id': acting.id,
            'owner_id': owner.id if owner and owner != acting else False,
            'action': action,
            'old_value': False if old is None or old is False else str(old),
            'new_value': False if new is None or new is False else str(new),
            'note': note or False,
            'cycle_id': cycle.id if cycle else False,
        }
        if record is not None and record:
            record.ensure_one()
            values.update(res_model=record._name, res_id=record.id,
                          res_name=record.sudo().display_name)
        return self.sudo().create(values)

    def action_open_record(self):
        self.ensure_one()
        if not self.res_model or not self.res_id:
            return False
        return {
            'type': 'ir.actions.act_window',
            'res_model': self.res_model,
            'res_id': self.res_id,
            'views': [(False, 'form')],
        }
