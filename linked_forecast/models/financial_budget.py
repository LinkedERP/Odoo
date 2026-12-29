from collections import defaultdict

from odoo import models


class LinkedForecastBudget(models.Model):
    """Link between a budget version and the Odoo Financial Budget (8.3).

    The Financial Budget belongs to Odoo Enterprise (account_reports). The
    bridge module linked_forecast_account_reports implements the three hooks
    below; without it, the version holds the app's own lines only.
    """
    _inherit = 'linked.forecast.budget'

    def _lf_financial_budget_items(self):
        """One amount per account and month (BUD-06).

        :return: list of ``{'account_id', 'date', 'amount'}`` with the amount
            in the sign of the budget lines: income negative, expenses positive.
        """
        self.ensure_one()
        totals = defaultdict(float)
        for (account_id, month), amount in list(self._lf_totals('actual').items()) + list(
                self._lf_totals('forecast').items()):
            totals[(account_id, month)] += amount
        currency = self.company_id.currency_id
        return [
            {'account_id': account_id, 'date': month, 'amount': currency.round(amount)}
            for (account_id, month), amount in sorted(totals.items(), key=lambda kv: (kv[0][1], kv[0][0]))
            if not currency.is_zero(amount)
        ]

    def _lf_create_financial_budget(self):
        """Create the Odoo Financial Budget of the version. Implemented by the bridge module."""
        return False

    def _lf_financial_budget_differences(self):
        """Differences between the Financial Budget read back from Odoo and the budget lines."""
        return []
