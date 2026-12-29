from odoo import models

# Expected name of the setting that marks a recurring item in Odoo
# Subscriptions. Verified in build step 1 (DC-03); only this name changes if
# Enterprise differs.
RECURRING_FIELD = 'recurring_invoice'


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _lf_engagement_type(self):
        """A recurring item is Recurring/SLA; a forecast above remaining is allowed (BR-06)."""
        self.ensure_one()
        product = self.product_id.sudo()
        if product and RECURRING_FIELD in product._fields and product[RECURRING_FIELD]:
            return 'recurring'
        return super()._lf_engagement_type()
