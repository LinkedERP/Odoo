from odoo import _, api, fields, models

from . import adapter


class LinkedForecastBudget(models.Model):
    _inherit = 'linked.forecast.budget'

    financial_budget_id = fields.Many2one(
        adapter.BUDGET_MODEL, string='Financial Budget', readonly=True, copy=False, ondelete='restrict')

    @api.model
    def _lf_system_fields(self):
        return super()._lf_system_fields() | {'financial_budget_id'}

    def _lf_create_financial_budget(self):
        """One Financial Budget per version, with one item per account and month (BUD-06)."""
        self.ensure_one()
        adapter.check_structure(self.env)
        cache = self.env.cr.cache
        cache[adapter.WRITE_MARKER] = True
        try:
            financial_budget = self.env[adapter.BUDGET_MODEL].sudo().create(adapter.budget_values(self))
            self.env[adapter.ITEM_MODEL].sudo().create([
                adapter.item_values(financial_budget, item) for item in self._lf_financial_budget_items()])
            self.sudo().write({
                'financial_budget_id': financial_budget.id,
                'financial_budget_ref': financial_budget.display_name,
            })
        finally:
            cache.pop(adapter.WRITE_MARKER, None)
        return financial_budget

    def _lf_financial_budget_differences(self):
        """Third control check, and the difference shown after a change outside the app (8.4, 8.5)."""
        self.ensure_one()
        if not self.financial_budget_id:
            return []
        expected = {
            (item['account_id'], item['date']): item['amount'] for item in self._lf_financial_budget_items()}
        found = adapter.read_items(self.env, self.financial_budget_id)
        return self._lf_compare(_('Financial Budget against the budget lines'), expected, found)
