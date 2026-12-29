from datetime import date

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.linked_forecast.tests.common import ForecastCommon

from ..models import adapter

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestFinancialBudgetBridge(ForecastCommon):
    """Financial Budget, third control check and protection (BUD-06, BUD-10, BUD-12).

    Locally these tests run against a stand-in with the expected structure.
    On staging they run against Odoo Enterprise, which is the real check.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('account.group_account_manager')
        cls.rent = cls.expense_account.copy({'name': 'Rent (test)', 'code': '600940'})
        for month in (9, 10, 11):
            cls.post_expense(cls.rent, 12000.0, date(2026, month, 5), partner=cls.vendor_a, lob=cls.lob_general)
        cls.order = cls.make_order([(cls.product_fixed, 1, 60000.0)])
        cls.cycle = cls.run_cycle()
        item = cls.item_of(cls.cycle, cls.director_a, cls.order)
        cls.set_amounts(item, {DEC: 20000.0, JAN: 20000.0, FEB: 20000.0})
        item.with_user(cls.director_a).write({'order_response': 'forecast', 'assumption': 'Per plan'})
        cls.review_of(cls.cycle, cls.director_a).with_user(cls.director_a).action_submit()
        review = cls.review_of(cls.cycle, cls.md)
        review.item_ids.with_user(cls.md).action_expense_accept()
        review.with_user(cls.md).action_submit()
        cls.Budget = cls.env['linked.forecast.budget']
        cls.FinancialBudget = cls.env[adapter.BUDGET_MODEL]
        cls.FinancialItem = cls.env[adapter.ITEM_MODEL]

    def generate(self):
        return self.Budget.with_user(self.md)._lf_generate(
            self.company, date(2026, 3, 1), date(2027, 2, 28), self.cycle)

    def test_financial_budget_is_created(self):
        """BUD-06: one Financial Budget per version, one item per account and month."""
        budget = self.generate()
        financial = budget.financial_budget_id
        self.assertTrue(financial)
        self.assertEqual((financial.name, financial.company_id), ('FY27.12', self.company))
        self.assertEqual(budget.financial_budget_ref, financial.display_name)
        items = self.FinancialItem.search([('budget_id', '=', financial.id)])
        self.assertEqual(len(items), 9, 'Six months of rent and three months of income.')
        keys = [(item.account_id.id, item.date) for item in items]
        self.assertEqual(len(keys), len(set(keys)))
        rent = items.filtered(lambda i: i.account_id == self.rent)
        self.assertEqual(sorted(rent.mapped('date')),
                         [date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1), DEC, JAN, FEB])
        # Sign as Odoo itself stores it (DC-11): expenses positive, income negative.
        self.assertEqual(set(rent.mapped('amount')), {12000.0})
        income = items.filtered(lambda i: i.account_id == self.income_ps)
        self.assertEqual(set(income.mapped('amount')), {-20000.0})
        self.assertFalse(budget.difference_text)

    def test_generated_budget_is_protected(self):
        """BUD-12: items of a generated Financial Budget cannot be created, changed or deleted."""
        budget = self.generate()
        financial = budget.financial_budget_id
        item = self.FinancialItem.search([('budget_id', '=', financial.id)], limit=1)
        for record in (item, item.sudo(), item.with_context(**{adapter.WRITE_MARKER: True})):
            with self.assertRaises(UserError):
                record.write({'amount': 1.0})
            with self.assertRaises(UserError):
                record.unlink()
        with self.assertRaises(UserError):
            self.FinancialItem.create({
                'budget_id': financial.id, 'account_id': self.rent.id, 'date': DEC, 'amount': 5.0})
        with self.assertRaises(UserError):
            financial.write({'name': 'Changed'})
        with self.assertRaises(UserError):
            financial.sudo().unlink()

    def test_other_budgets_stay_editable(self):
        self.generate()
        manual = self.FinancialBudget.create({'name': 'Manual budget', 'company_id': self.company.id})
        item = self.FinancialItem.create({
            'budget_id': manual.id, 'account_id': self.rent.id, 'date': DEC, 'amount': 100.0})
        item.write({'amount': 150.0})
        self.assertEqual(item.amount, 150.0)
        with self.assertRaises(UserError):
            item.write({'budget_id': self.Budget.search([], limit=1).financial_budget_id.id})
        item.unlink()
        manual.unlink()

    def test_difference_made_outside_the_app_is_shown(self):
        """8.5: a change made outside the functions of the app is shown on the version."""
        budget = self.generate()
        item = self.FinancialItem.search([
            ('budget_id', '=', budget.financial_budget_id.id), ('account_id', '=', self.rent.id),
            ('date', '=', JAN)])
        self.env.cr.execute('UPDATE account_report_budget_item SET amount = amount + 250 WHERE id = %s', [item.id])
        self.env.invalidate_all()
        self.assertIn('Jan 2027', budget.difference_text)
        self.assertIn('250.00', budget.difference_text)

    def test_third_control_check_cancels_generation(self):
        """BUD-10: a Financial Budget that differs from the budget lines cancels the generation."""
        original = adapter.read_items

        def altered(env, financial_budget):
            totals = original(env, financial_budget)
            totals[next(iter(totals))] += 0.05
            return totals

        adapter.read_items = altered
        try:
            with self.assertRaises(UserError) as error:
                self.generate()
        finally:
            adapter.read_items = original
        self.assertIn('Financial Budget against the budget lines', str(error.exception))
        self.assertFalse(self.Budget.search([('company_id', '=', self.company.id)]))
        self.assertFalse(self.FinancialBudget.search([('company_id', '=', self.company.id)]))

    def test_structure_check(self):
        original = dict(adapter.ITEM_FIELDS)
        adapter.ITEM_FIELDS['amount'] = 'no_such_field'
        try:
            with self.assertRaises(UserError) as error:
                adapter.check_structure(self.env)
        finally:
            adapter.ITEM_FIELDS.update(original)
        self.assertIn('no_such_field', str(error.exception))
