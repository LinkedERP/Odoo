from odoo import fields, models

from .res_company import COMPLETED_FIELD_DOMAIN


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    lf_enabled = fields.Boolean(related='company_id.lf_enabled', readonly=False)
    lf_completed_field_id = fields.Many2one(
        related='company_id.lf_completed_field_id', readonly=False, domain=COMPLETED_FIELD_DOMAIN)
    lf_completed_value = fields.Char(related='company_id.lf_completed_value', readonly=False)
    lf_completed_field_type = fields.Selection(related='company_id.lf_completed_field_id.ttype')
    lf_lob_plan_id = fields.Many2one(related='company_id.lf_lob_plan_id', readonly=False)
    lf_default_lob_id = fields.Many2one(related='company_id.lf_default_lob_id', readonly=False)
    lf_default_md_id = fields.Many2one(related='company_id.lf_default_md_id', readonly=False)
    lf_average_months = fields.Integer(related='company_id.lf_average_months', readonly=False)
    lf_exchange_tolerance = fields.Float(related='company_id.lf_exchange_tolerance', readonly=False)
    lf_new_year_open_to = fields.Date(related='company_id.lf_new_year_open_to')

    def action_lf_open_new_year(self):
        self.ensure_one()
        return self.company_id.action_lf_open_new_year()
