from collections import defaultdict
from datetime import date
from unittest.mock import patch

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)
FY_FROM, FY_TO = date(2026, 3, 1), date(2027, 2, 28)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestBudget(ForecastCommon):
    """Budget generation and control checks (BUD-01 to BUD-13, BR-15 to BR-17)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Budget = cls.env['linked.forecast.budget']
        cls.rent = cls.expense_account.copy({'name': 'Rent (test)', 'code': '600940'})
        for month in (9, 10, 11):
            cls.post_expense(cls.rent, 12000.0, date(2026, month, 5), partner=cls.vendor_a, lob=cls.lob_general)
        cls.order_a = cls.make_order([(cls.product_fixed, 1, 100000.0)])
        cls.invoice(cls.order_a, '2026-10-20', quantities={cls.product_fixed: 0.4})
        cls.order_b = cls.make_order([(cls.product_fixed_arr, 1, 30000.0, cls.lob_arr)], user=cls.director_b)

    def prepare(self, submit_b=True):
        """Open the cycle and submit the reviews."""
        cycle = self.run_cycle()
        self.respond(cycle, self.director_a, self.order_a, {DEC: 20000.0, JAN: 20000.0, FEB: 20000.0})
        self.submit(cycle, self.director_a)
        if submit_b:
            self.respond(cycle, self.director_b, self.order_b, {DEC: 0.0, JAN: 30000.0, FEB: 0.0})
            self.submit(cycle, self.director_b)
        self.submit(cycle, self.md)
        return cycle

    def respond(self, cycle, user, order, amounts):
        item = self.item_of(cycle, user, order)
        self.set_amounts(item, amounts)
        item.with_user(user).write({'order_response': 'forecast', 'assumption': 'Per plan'})
        self.assertTrue(item.done, item.issues)

    def submit(self, cycle, user):
        review = self.review_of(cycle, user)
        for item in review.item_ids.filtered(lambda i: i.kind == 'expense' and not i.expense_response):
            item.with_user(user).action_expense_accept()
        review.with_user(user).action_submit()

    def generate(self, cycle, date_from=FY_FROM, date_to=FY_TO, name=None):
        return self.Budget.with_user(self.md)._lf_generate(self.company, date_from, date_to, cycle, name=name)

    def ledger(self, account, date_to):
        return sum(self.env['account.move.line'].search([
            ('company_id', '=', self.company.id), ('parent_state', '=', 'posted'),
            ('account_id', '=', account.id), ('date', '>=', FY_FROM), ('date', '<=', date_to)]).mapped('balance'))

    def test_actuals_and_forecast(self):
        """BUD-03 to BUD-06, BR-15: closed months hold actuals, later months the submitted forecast."""
        cycle = self.prepare()
        budget = self.generate(cycle)
        self.assertEqual(budget.name, 'FY27.12', 'BR-17: financial year and first forecast month.')
        self.assertEqual(budget.first_forecast_month, DEC)
        self.assertFalse(budget.warnings)
        actual = budget.line_ids.filtered(lambda l: l.source == 'actual')
        forecast = budget.line_ids.filtered(lambda l: l.source == 'forecast')
        self.assertTrue(all(line.date < DEC for line in actual))
        self.assertTrue(all(line.date >= DEC for line in forecast))

        rent_actual = actual.filtered(lambda l: l.account_id == self.rent)
        self.assertEqual(sorted(rent_actual.mapped('date')), [date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1)])
        self.assertEqual(set(rent_actual.mapped('amount')), {12000.0})
        self.assertEqual(rent_actual.mapped('partner_id'), self.vendor_a)
        self.assertEqual(rent_actual.mapped('lob_id'), self.lob_general)
        self.assertEqual(set(rent_actual.mapped('ie')), {'expense'})
        income_actual = actual.filtered(lambda l: l.account_id == self.income_ps)
        self.assertEqual(sum(income_actual.mapped('amount')), -40000.0, 'Income is negative.')
        self.assertEqual(income_actual.lob_id, self.lob_ps)
        self.assertEqual(income_actual.partner_id, self.customer)
        for account in (self.rent, self.income_ps):
            self.assertAlmostEqual(
                sum(actual.filtered(lambda l: l.account_id == account).mapped('amount')),
                self.ledger(account, date(2026, 11, 30)), places=2)

        rent_forecast = forecast.filtered(lambda l: l.account_id == self.rent)
        self.assertEqual({l.date: l.amount for l in rent_forecast}, {DEC: 12000.0, JAN: 12000.0, FEB: 12000.0})
        self.assertEqual(set(rent_forecast.mapped('owner_id')), {self.md})
        ps_forecast = forecast.filtered(lambda l: l.account_id == self.income_ps)
        self.assertEqual({l.date: l.amount for l in ps_forecast}, {DEC: -20000.0, JAN: -20000.0, FEB: -20000.0})
        self.assertEqual(set(ps_forecast.mapped('reference')), {self.order_a.name})
        arr_forecast = forecast.filtered(lambda l: l.account_id == self.income_arr)
        self.assertEqual({l.date: l.amount for l in arr_forecast}, {JAN: -30000.0})
        self.assertEqual(arr_forecast.lob_id, self.lob_arr)
        self.assertEqual(budget.total_income, 40000.0 + 60000.0 + 30000.0)
        self.assertEqual(budget.total_expense, 36000.0 + 36000.0)
        self.assertEqual(budget.result, budget.total_income - budget.total_expense)
        self.assertTrue(self.env['linked.forecast.event'].search(
            [('action', '=', 'budget_generated'), ('res_id', '=', budget.id)]))

    def test_posting_after_cutoff_is_not_an_actual(self):
        """BUD-03: the current month holds the forecast, not what has been posted so far."""
        self.post_expense(self.rent, 999.0, '2026-12-02', partner=self.vendor_a)
        cycle = self.prepare()
        budget = self.generate(cycle)
        december = budget.line_ids.filtered(lambda l: l.account_id == self.rent and l.date == DEC)
        self.assertEqual(december.mapped('source'), ['forecast'])
        self.assertEqual(december.amount, 12000.0)

    def test_late_posting_in_a_closed_month(self):
        """BR-16: a new version takes up a posting made later in a closed month."""
        cycle = self.prepare()
        first = self.generate(cycle)
        self.post_expense(self.rent, 500.0, '2026-10-28', partner=self.vendor_b)
        second = self.generate(cycle)
        self.assertEqual(second.name, 'FY27.12a', 'BR-17: a letter is added for a further version.')

        def october(budget):
            return sum(budget.line_ids.filtered(
                lambda l: l.account_id == self.rent and l.date == date(2026, 10, 1)).mapped('amount'))

        self.assertEqual((october(first), october(second)), (12000.0, 12500.0))
        self.assertEqual(self.generate(cycle).name, 'FY27.12b')
        with self.assertRaises(UserError):
            self.generate(cycle, name='FY27.12')

    def test_analytic_split_adds_up_to_the_ledger(self):
        """An amount split over two LOBs is reported per LOB and still agrees with the ledger."""
        move = self.post_expense(self.rent, 1000.01, '2026-11-20', partner=self.vendor_b)
        line = move.line_ids.filtered(lambda l: l.account_id == self.rent)
        line.analytic_distribution = {str(self.lob_ps.id): 33.33, str(self.lob_arr.id): 33.33}
        cycle = self.prepare()
        budget = self.generate(cycle)
        rows = budget.line_ids.filtered(
            lambda l: l.account_id == self.rent and l.date == date(2026, 11, 1) and l.partner_id == self.vendor_b)
        by_lob = defaultdict(float)
        for row in rows:
            by_lob[row.lob_id] += row.amount
        self.assertEqual(by_lob[self.lob_ps], 333.30)
        self.assertEqual(by_lob[self.lob_arr], 333.30)
        self.assertAlmostEqual(sum(by_lob.values()), 1000.01, places=2)

    def test_missing_review_uses_last_submission(self):
        """BUD-02: an unsubmitted review gives a warning; its last submitted forecast is marked not refreshed."""
        with freeze_time('2026-11-03 08:00:00'):
            november = self.run_cycle()
            self.respond(november, self.director_b, self.order_b,
                         {date(2026, 11, 1): 0.0, DEC: 10000.0, JAN: 10000.0, FEB: 10000.0})
            self.submit(november, self.director_b)
        cycle = self.prepare(submit_b=False)
        self.assertEqual(self.review_of(cycle, self.director_b).state, 'draft')
        budget = self.generate(cycle)
        self.assertIn(self.director_b.name, budget.warnings)
        arr = budget.line_ids.filtered(lambda l: l.account_id == self.income_arr)
        self.assertEqual({l.date: l.amount for l in arr}, {DEC: -10000.0, JAN: -10000.0, FEB: -10000.0})
        self.assertEqual(set(arr.mapped('not_refreshed')), {True})
        ps = budget.line_ids.filtered(lambda l: l.account_id == self.income_ps and l.source == 'forecast')
        self.assertEqual(set(ps.mapped('not_refreshed')), {False})

    def test_missing_review_without_history(self):
        cycle = self.prepare(submit_b=False)
        budget = self.generate(cycle)
        self.assertIn(self.director_b.name, budget.warnings)
        self.assertFalse(budget.line_ids.filtered(lambda l: l.account_id == self.income_arr))

    def test_only_the_current_version_is_used(self):
        """CYC-09: a resubmission replaces the earlier version in the next budget."""
        cycle = self.prepare()
        review = self.review_of(cycle, self.director_b)
        review.with_user(self.md)._lf_reopen('Renewal moved to February')
        self.set_amounts(self.item_of(cycle, self.director_b, self.order_b), {JAN: 0.0, FEB: 30000.0})
        # A reopened review still counts with its last submission.
        budget = self.generate(cycle)
        arr = budget.line_ids.filtered(lambda l: l.account_id == self.income_arr)
        self.assertEqual({l.date: l.amount for l in arr}, {JAN: -30000.0})
        self.submit(cycle, self.director_b)
        budget = self.generate(cycle)
        arr = budget.line_ids.filtered(lambda l: l.account_id == self.income_arr)
        self.assertEqual({l.date: l.amount for l in arr}, {FEB: -30000.0})

    def test_difference_cancels_generation(self):
        """BUD-10: any difference above 0.01 in a control check means nothing is created."""
        cycle = self.prepare()
        original = type(self.Budget)._lf_totals

        def altered(budget, source):
            totals = original(budget, source)
            if source == 'actual':
                key = next(iter(totals))
                totals[key] += 0.02
            return totals

        with patch.object(type(self.Budget), '_lf_totals', altered), self.assertRaises(UserError) as error:
            self.generate(cycle)
        self.assertIn('Nothing was created', str(error.exception))
        self.assertIn('difference 0.02', str(error.exception))
        self.assertFalse(self.Budget.search([('company_id', '=', self.company.id)]))

    def test_rounding_within_tolerance(self):
        budget = self.Budget.new({'company_id': self.company.id})
        key = (self.rent.id, DEC)
        self.assertFalse(budget._lf_compare('Check', {key: 100.00}, {key: 100.01}))
        self.assertTrue(budget._lf_compare('Check', {key: 100.00}, {key: 100.02}))
        self.assertTrue(budget._lf_compare('Check', {}, {key: 5.0}))

    def test_protection(self):
        """BUD-01 and BUD-12: only an MD generates; a generated version cannot be changed or deleted."""
        cycle = self.prepare()
        with self.assertRaises(AccessError):
            self.Budget.with_user(self.director_a)._lf_generate(self.company, FY_FROM, FY_TO, cycle)
        with self.assertRaises(AccessError):
            self.env['linked.forecast.generate.budget'].with_user(self.director_a).create(
                {'company_id': self.company.id})
        budget = self.generate(cycle)
        for record in (budget.with_user(self.md), budget.sudo()):
            with self.assertRaises(UserError):
                record.write({'name': 'Changed'})
            with self.assertRaises(UserError):
                record.unlink()
            with self.assertRaises(UserError):
                record.line_ids[0].write({'amount': 0.0})
            with self.assertRaises(UserError):
                record.line_ids[0].unlink()
        with self.assertRaises(AccessError):
            self.env['linked.forecast.budget.line'].with_user(self.md).create({
                'budget_id': budget.id, 'date': DEC, 'account_id': self.rent.id,
                'currency_id': self.currency.id, 'source': 'forecast'})
        with self.assertRaises(AccessError):
            budget.with_user(self.director_a).read(['name'])

    def test_wizard_preview_and_generate(self):
        """BUD-09: preview with totals and the change from the previous version, then generate."""
        cycle = self.prepare()
        Wizard = self.env['linked.forecast.generate.budget'].with_user(self.md)
        wizard = Wizard.create({'company_id': self.company.id})
        self.assertEqual((wizard.cycle_id, wizard.date_from, wizard.date_to), (cycle, FY_FROM, FY_TO))
        wizard.action_preview()
        self.assertEqual((wizard.state, wizard.name), ('preview', 'FY27.12'))
        self.assertEqual(wizard.total_income, 130000.0)
        self.assertEqual(wizard.total_expense, 72000.0)
        self.assertFalse(wizard.previous_budget_id)
        action = wizard.action_generate()
        budget = self.Budget.browse(action['res_id'])
        self.assertEqual(budget.result, 58000.0)
        self.post_expense(self.rent, 500.0, '2026-10-28', partner=self.vendor_b)
        second = Wizard.create({'company_id': self.company.id})
        second.action_preview()
        self.assertEqual(second.previous_budget_id, budget)
        self.assertEqual(second.name, 'FY27.12a')
        changed = second.line_ids.filtered(lambda l: abs(l.change) > 0.005)
        self.assertEqual((changed.month, changed.account_id, changed.change),
                         (date(2026, 10, 1), self.rent, 500.0))

    def test_new_year_needs_twelve_months(self):
        """BUD-11: a new financial year needs every expense line for all 12 months."""
        cycle = self.prepare()
        next_from, next_to = self.company._lf_fiscal_year(date(2027, 3, 1))
        self.assertEqual((next_from, next_to.replace(day=1)), (date(2027, 3, 1), date(2028, 2, 1)))
        with self.assertRaises(UserError) as error:
            self.generate(cycle, next_from, next_to)
        self.assertIn('Rent (test)', str(error.exception))
        self.assertIn('Mar 2027', str(error.exception))

        self.company.with_user(self.md).action_lf_open_new_year()
        review = self.review_of(cycle, self.md)
        review.with_user(self.md)._lf_reopen('New-year forecast')
        self.submit(cycle, self.md)
        budget = self.generate(cycle, next_from, next_to)
        self.assertEqual(budget.name, 'FY28.03')
        self.assertFalse(budget.line_ids.filtered(lambda l: l.source == 'actual'))
        rent = budget.line_ids.filtered(lambda l: l.account_id == self.rent)
        self.assertEqual(len(rent), 12)
        self.assertEqual(set(rent.mapped('amount')), {12000.0})
        self.assertIn('No income is forecast', budget.warnings)

    def test_other_company_is_left_alone(self):
        """BS-06: no amounts of another company are included, and its budgets are unchanged."""
        other_data = self.setup_other_company()
        other = other_data['company']
        self.env['account.move'].with_company(other).create({
            'move_type': 'entry', 'date': '2026-10-06', 'company_id': other.id,
            'journal_id': other_data['default_journal_misc'].id,
            'line_ids': [
                Command.create({'account_id': other_data['default_account_expense'].id, 'debit': 77777.77}),
                Command.create({'account_id': other_data['default_account_payable'].id, 'credit': 77777.77}),
            ],
        }).action_post()
        other_cycle = self.Cycle.sudo().create({
            'company_id': other.id, 'month': '2026-12-01', 'cutoff_date': '2026-11-30'})
        other_budget = self.Budget.sudo().create({
            'name': 'FY27.12', 'company_id': other.id, 'date_from': FY_FROM, 'date_to': FY_TO,
            'cycle_id': other_cycle.id})
        stamp = other_budget.write_date
        cycle = self.prepare()
        budget = self.generate(cycle)
        self.assertEqual(budget.name, 'FY27.12', 'The name is proposed per company.')
        self.assertEqual(budget.line_ids.mapped('company_id'), self.company)
        self.assertEqual(budget.total_expense, 72000.0)
        self.assertFalse(budget.line_ids.filtered(lambda l: abs(abs(l.amount) - 77777.77) < 0.005))
        self.assertEqual((other_budget.write_date, len(other_budget.line_ids)), (stamp, 0))
        self.assertEqual(self.Budget.sudo().search_count([('company_id', '=', other.id)]), 1)

    def test_new_year_specification_cases(self):
        """BS-08 and BS-09: every expense line is needed for the new year; months without income are listed."""
        cycle = self.run_cycle()
        self.company.with_user(self.md).action_lf_open_new_year()
        income_months = [date(2027, month, 1) for month in range(3, 9)]
        amounts = {DEC: 0.0, JAN: 0.0, FEB: 0.0}
        amounts.update({month: 10000.0 for month in income_months})
        self.respond(cycle, self.director_a, self.order_a, amounts)
        self.submit(cycle, self.director_a)
        self.respond(cycle, self.director_b, self.order_b, {DEC: 0.0, JAN: 30000.0, FEB: 0.0})
        self.submit(cycle, self.director_b)
        self.submit(cycle, self.md)
        next_from, next_to = self.company._lf_fiscal_year(date(2027, 3, 1))

        # BS-08: an expense line that is not part of the submitted forecast stops the generation.
        insurance = self.expense_account.copy({'name': 'Insurance (test)', 'code': '600950'})
        self.env['linked.forecast.account'].with_user(self.md).create({
            'account_id': insurance.id, 'company_id': self.company.id})
        with self.assertRaises(UserError) as error:
            self.generate(cycle, next_from, next_to)
        message = str(error.exception)
        self.assertIn('Insurance (test)', message)
        self.assertIn('Jun 2027', message)
        self.assertNotIn('Rent (test)', message)
        self.assertFalse(self.Budget.search([('company_id', '=', self.company.id)]))

        # BS-09: the expenses are complete; no income is forecast from September.
        self.review_of(cycle, self.md).with_user(self.md)._lf_reopen('Insurance added')
        self.submit(cycle, self.md)
        budget = self.generate(cycle, next_from, next_to)
        self.assertEqual(budget.name, 'FY28.03')
        self.assertIn('No income is forecast for: Sep 2027, Oct 2027, Nov 2027, Dec 2027, Jan 2028, Feb 2028',
                      budget.warnings)
        income = budget.line_ids.filtered(lambda l: l.ie == 'income')
        self.assertEqual(sorted(income.mapped('date')), income_months)
        self.assertEqual(set(income.mapped('amount')), {-10000.0})
        # The new line is part of the submitted forecast for all 12 months, at nil; nil months carry no budget line.
        submitted = self.review_of(cycle, self.md).submission_ids.filtered(lambda s: s.state == 'current').line_ids
        self.assertEqual(
            len(submitted.filtered(lambda l: l.account_id == insurance and next_from <= l.month <= next_to)), 12)
        self.assertFalse(budget.line_ids.filtered(lambda l: l.account_id == insurance))

    def test_closed_year_is_refused(self):
        cycle = self.prepare()
        with self.assertRaises(UserError):
            self.generate(cycle, date(2025, 3, 1), date(2026, 2, 28))

    def test_export_layout(self):
        """BUD-13: the export template carries the August 2026 column layout."""
        export = self.env.ref('linked_forecast.export_budget_lines_august_2026')
        self.assertEqual(export.resource, 'linked.forecast.budget.line')
        names = export.export_fields.mapped('name')
        self.assertEqual(len(names), 14)
        Line = self.env['linked.forecast.budget.line']
        for name in names:
            self.assertIn(name.split('/')[0], Line._fields)
