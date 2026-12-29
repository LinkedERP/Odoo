from datetime import date

from freezegun import freeze_time

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestExpenses(ForecastCommon):
    """Expense lines, patterns, actuals and ownership (EXP-01 to EXP-20, BR-11 to BR-14)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bank = cls.expense_account.copy({'name': 'Bank charges (test)', 'code': '600910'})
        cls.software = cls.expense_account.copy({'name': 'Software subscriptions (test)', 'code': '600920'})
        cls.Setup = cls.env['linked.forecast.account']
        cls.Expense = cls.env['linked.forecast.expense']
        # Three months of bank charges; the third holds a once-off amount.
        cls.post_expense(cls.bank, 3000.00, '2026-09-15', lob=cls.lob_ps)
        cls.post_expense(cls.bank, 2400.00, '2026-10-15', lob=cls.lob_ps)
        cls.post_expense(cls.bank, 87600.00, '2026-11-15', lob=cls.lob_ps)

    def line_of(self, account, partner=None):
        return self.Expense.search([('account_id', '=', account.id), ('partner_id', '=', partner.id if partner else False),
                                    ('is_no_vendor', '=', False)])

    def amounts(self, item):
        return {a.month: a.amount for a in item.amount_ids}

    def test_new_account_is_listed_and_proposed(self):
        """EXP-01, EXP-18, BR-14: an account with postings is listed for set-up, with the LOB used most."""
        cycle = self.run_cycle()
        setup = self.Setup.search([('account_id', '=', self.bank.id)])
        self.assertEqual((setup.level, setup.in_scope, setup.is_reviewed, setup.restricted),
                         ('account', True, False, False))
        line = self.line_of(self.bank)
        self.assertEqual(line.owner_id, self.md, 'Unassigned lines go to the default Managing Director.')
        self.assertEqual(line.lob_id, self.lob_ps)
        self.assertEqual(line.pattern, 'average')
        item = self.item_of(cycle, self.md, line)
        self.assertEqual((item.kind, item.step), ('expense', 7))
        income_setup = self.Setup.search([('account_id', '=', self.income_ps.id)])
        self.assertFalse(income_setup, 'Income accounts without postings are not listed.')

    def test_average_and_exclusion(self):
        """BR-11: the average of three months is 31 000.00; with 81 000.00 excluded, 4 000.00."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line)
        self.assertEqual(line.average, 31000.00)
        self.assertEqual(self.amounts(item), {DEC: 31000.00, JAN: 31000.00, FEB: 31000.00})
        november = line.recent_actual_ids.filtered(lambda a: a.month == date(2026, 11, 1))
        self.assertEqual(november.amount, 87600.00)
        with self.assertRaises(UserError):
            november.with_user(self.md).write({'excluded_amount': 81000.00})
        november.with_user(self.md).write({'excluded_amount': 81000.00, 'exclusion_reason': 'Once-off fee'})
        self.assertEqual(line.average, 4000.00)
        self.assertEqual(self.amounts(item), {DEC: 4000.00, JAN: 4000.00, FEB: 4000.00})
        with self.assertRaises(AccessError):
            november.with_user(self.md).write({'amount': 1.0})
        event = self.env['linked.forecast.event'].search([('action', '=', 'actual_exclusion')])
        self.assertEqual(len(event), 1)
        # A whole month excluded: the average is taken over the two remaining months.
        november.with_user(self.md).write({'exclude_month': True, 'excluded_amount': 0.0})
        self.assertEqual(line.average, round((3000.00 + 2400.00) / 2, 2))

    def test_month_without_postings_counts_as_nil(self):
        self.post_expense(self.software, 3000.0, '2026-09-10')
        self.post_expense(self.software, 6000.0, '2026-11-10')
        self.run_cycle()
        self.assertEqual(self.line_of(self.software).average, 3000.0)

    def test_accept_and_amend(self):
        """EXP-11 to EXP-14: accept the proposal, or amend the pattern with a written assumption."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line).with_user(self.md)
        self.assertFalse(item.done)
        item.action_expense_accept()
        self.assertTrue(item.done, item.issues)
        with self.assertRaises(UserError):
            item.write({'exp_pattern': 'fixed', 'exp_amount': 25100.0})
        item.write({'exp_pattern': 'fixed', 'exp_amount': 25100.0, 'exp_assumption': 'New fee schedule from the bank'})
        self.assertEqual(self.amounts(item), {DEC: 25100.0, JAN: 25100.0, FEB: 25100.0})
        self.assertEqual(item.expense_response, 'amend', 'A change after acceptance becomes an amendment.')
        self.assertTrue(item.done, item.issues)
        events = self.env['linked.forecast.event'].search(
            [('action', '=', 'expense_line_changed'), ('res_id', '=', line.id)])
        self.assertTrue(events)
        self.assertIn('pattern=average', events[-1].old_value)
        self.assertIn('pattern=fixed', events[0].new_value)

    def test_patterns_on_the_line(self):
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line).with_user(self.md)
        item.write({'exp_pattern': 'qty_rate', 'exp_quantity': 15, 'exp_rate': 34.55, 'exp_assumption': '15 users'})
        self.assertEqual(self.amounts(item), {DEC: 518.25, JAN: 518.25, FEB: 518.25})
        item.write({'exp_pattern': 'growing', 'exp_quantity': 21, 'exp_quantity_step': 1, 'exp_rate': 25.0,
                    'exp_start_month': '2026-12-15'})
        self.assertEqual(self.amounts(item), {DEC: 525.0, JAN: 550.0, FEB: 575.0})
        item.write({'exp_pattern': 'periodic', 'exp_amount': 8400.0, 'exp_start_month': '2026-08-01',
                    'exp_interval_months': 3})
        self.assertEqual(self.amounts(item), {DEC: 0.0, JAN: 0.0, FEB: 8400.0})
        item.write({'exp_pattern': 'once', 'exp_amount': 75000.0, 'exp_start_month': '2027-01-01'})
        self.assertEqual(self.amounts(item), {DEC: 0.0, JAN: 75000.0, FEB: 0.0})
        item.write({'expense_response': 'nil'})
        self.assertEqual(line.pattern, 'nil')
        self.assertEqual(self.amounts(item), {DEC: 0.0, JAN: 0.0, FEB: 0.0})
        self.assertTrue(item.done, item.issues)

    def test_single_month_override(self):
        """EXP-13 and BR-12: an override changes one month and leaves the pattern alone."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line).with_user(self.md)
        item.write({'exp_pattern': 'fixed', 'exp_amount': 1500.0, 'exp_assumption': 'Monthly fee'})
        Override = self.env['linked.forecast.expense.override'].with_user(self.md)
        override = Override.create({'expense_id': line.id, 'month': '2027-01-20', 'amount': 15000.0,
                                    'reason': 'Annual licence true-up'})
        self.assertEqual(override.month, JAN)
        self.assertEqual(self.amounts(item), {DEC: 1500.0, JAN: 15000.0, FEB: 1500.0})
        self.assertEqual((line.pattern, line.amount), ('fixed', 1500.0))
        submission = self.submit(cycle, self.md)
        january = submission.line_ids.filtered(lambda l: l.expense_id == line and l.month == JAN)
        self.assertIn('Annual licence true-up', january.assumption)
        self.assertEqual(january.amount, 15000.0)

    def submit(self, cycle, user):
        review = self.review_of(cycle, user)
        for item in review.item_ids.filtered(lambda i: i.kind == 'expense' and not i.expense_response):
            item.with_user(user).action_expense_accept()
        review.with_user(user).action_submit()
        return review.submission_ids.filtered(lambda s: s.state == 'current')

    def test_vendor_level(self):
        """EXP-02, EXP-03 and TD-04: one line per vendor, and a 'No vendor' line."""
        self.post_expense(self.software, 1000.0, '2026-10-10', partner=self.vendor_a)
        self.post_expense(self.software, 2000.0, '2026-11-10', partner=self.vendor_b)
        self.post_expense(self.software, 300.0, '2026-11-12')
        cycle = self.run_cycle()
        setup = self.Setup.search([('account_id', '=', self.software.id)])
        self.assertEqual(len(setup.expense_ids), 1)
        setup.with_user(self.md).write({'level': 'vendor'})
        self.assertTrue(setup.is_reviewed)
        lines = self.Expense.search([('account_setup_id', '=', setup.id)])
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines.partner_id, self.vendor_a | self.vendor_b)
        no_vendor = lines.filtered('is_no_vendor')
        self.assertEqual(no_vendor.average, 100.0)
        self.assertEqual(lines.filtered(lambda l: l.partner_id == self.vendor_b).average, round(2000.0 / 3, 2))
        review = self.review_of(cycle, self.md)
        self.assertEqual(len(review.item_ids.filtered(lambda i: i.expense_id in lines)), 3)
        # EXP-15: a new line by description, while the vendor is not yet known.
        new_line = self.Expense.with_user(self.md).create({
            'account_setup_id': setup.id, 'description': 'New HR system', 'pattern': 'fixed',
            'amount': 4000.0, 'assumption': 'Quote received', 'lob_id': self.lob_general.id})
        self.assertTrue(review.item_ids.filtered(lambda i: i.expense_id == new_line))
        self.assertEqual(new_line.average, 0.0)

    def test_assignment_and_restriction(self):
        """EXP-05 to EXP-07: assignment by account or vendor; restricted accounts only to an MD."""
        self.make_order([(self.product_fixed, 1, 1000.0)])
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        setup = line.account_setup_id
        review_a = self.review_of(cycle, self.director_a)
        self.assertFalse(review_a.item_ids.filtered(lambda i: i.expense_id == line))
        with self.assertRaises(AccessError):
            setup.with_user(self.director_a).write({'owner_id': self.director_a.id})
        setup.with_user(self.md).write({'owner_id': self.director_a.id})
        self.assertEqual(line.owner_id, self.director_a)
        self.assertTrue(review_a.item_ids.filtered(lambda i: i.expense_id == line))
        self.assertFalse(self.review_of(cycle, self.md).item_ids.filtered(lambda i: i.expense_id == line))
        line.with_user(self.md).write({'assigned_owner_id': self.director_b.id})
        self.assertEqual(line.owner_id, self.director_b, 'An assignment on the line takes precedence.')
        self.assertTrue(self.review_of(cycle, self.director_b).item_ids.filtered(lambda i: i.expense_id == line))
        with self.assertRaises(ValidationError):
            setup.with_user(self.md).write({'restricted': True})
        line.with_user(self.md).write({'assigned_owner_id': False})
        setup.with_user(self.md).write({'owner_id': False})
        setup.with_user(self.md).write({'restricted': True})
        with self.assertRaises(ValidationError):
            line.with_user(self.md).write({'assigned_owner_id': self.director_a.id})
        events = self.env['linked.forecast.event'].search([('action', '=', 'expense_assignment_changed')])
        self.assertTrue(events)

    def test_payroll_account_is_proposed_restricted(self):
        payroll = self.expense_account.copy({'name': 'Salaries and wages (test)', 'code': '600930'})
        self.post_expense(payroll, 50000.0, '2026-11-25')
        self.run_cycle()
        setup = self.Setup.search([('account_id', '=', payroll.id)])
        self.assertTrue(setup.restricted)
        self.assertEqual(setup.expense_ids.owner_id, self.md)

    def test_owner_rules(self):
        """A director changes only the forecast of their own lines; amounts follow the pattern."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        line.account_setup_id.with_user(self.md).write({'owner_id': self.director_a.id})
        item = self.item_of(cycle, self.director_a, line)
        with self.assertRaises(AccessError):
            item.with_user(self.director_b).write({'exp_pattern': 'nil', 'exp_assumption': 'x'})
        with self.assertRaises(AccessError):
            line.with_user(self.director_a).write({'assigned_owner_id': self.director_a.id})
        with self.assertRaises(UserError):
            item.amount_ids[0].with_user(self.director_a).write({'amount': 1.0})
        with self.assertRaises(AccessError):
            self.Expense.with_user(self.director_a).create({'account_setup_id': line.account_setup_id.id,
                                                            'description': 'Own line'})
        item.with_user(self.director_a).write({'exp_lob_id': self.lob_arr.id})
        self.assertEqual(line.lob_id, self.lob_arr)

    def test_lob_is_required(self):
        """EXP-17: a line without a LOB blocks the review."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line).with_user(self.md)
        item.action_expense_accept()
        item.write({'exp_lob_id': False})
        self.assertFalse(item.done)
        self.assertIn('EXP-17', item.issues)

    def test_new_year_forecasting(self):
        """CYC-10, EXP-20: once opened by an MD, expense lines are forecast to the end of the next year."""
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line)
        self.assertEqual(len(item.amount_ids), 3)
        with self.assertRaises(AccessError):
            self.company.with_user(self.director_a).action_lf_open_new_year()
        self.company.with_user(self.md).action_lf_open_new_year()
        self.assertEqual(self.company.lf_new_year_open_to.replace(day=1), date(2028, 2, 1))
        self.assertEqual(len(item.amount_ids), 15)
        self.assertEqual(max(item.amount_ids.mapped('month')), date(2028, 2, 1))
        item.with_user(self.md).write({
            'exp_pattern': 'periodic', 'exp_amount': 5000.0, 'exp_start_month': '2027-01-01',
            'exp_interval_months': 12, 'exp_assumption': 'Annual audit fee'})
        hits = sorted(a.month for a in item.amount_ids if a.amount)
        self.assertEqual(hits, [JAN, date(2028, 1, 1)])
        with self.assertRaises(UserError):
            self.company.with_user(self.md).action_lf_open_new_year()

    def test_foreign_currency_needs_a_rate(self):
        """EXP-16 and BR-08: a line without an exchange rate on or before the date is refused."""
        currency = self.env['res.currency'].create({'name': 'ZZT', 'symbol': 'Zt', 'rounding': 0.01})
        self.env['res.currency.rate'].create({
            'currency_id': currency.id, 'company_id': self.company.id, 'name': '2027-01-15', 'rate': 0.5})
        cycle = self.run_cycle()
        line = self.line_of(self.bank)
        item = self.item_of(cycle, self.md, line).with_user(self.md)
        item.write({'exp_pattern': 'fixed', 'exp_amount': 100.0, 'exp_currency_id': currency.id,
                    'exp_assumption': 'Licence billed in ZZT'})
        self.assertEqual(item.currency_id, currency)
        with self.assertRaises(UserError) as error:
            self.submit(cycle, self.md)
        self.assertIn('ZZT', str(error.exception))
        self.env['res.currency.rate'].create({
            'currency_id': currency.id, 'company_id': self.company.id, 'name': '2026-12-01', 'rate': 0.25})
        submission = self.submit(cycle, self.md)
        lines = submission.line_ids.filtered(lambda l: l.expense_id == line)
        self.assertEqual(set(lines.mapped('rate')), {4.0})
        self.assertEqual(set(lines.mapped('amount_company')), {400.0})
        self.assertEqual(set(lines.mapped('rate_date')), {date(2026, 12, 1)})

    def test_cost_of_sales_warning(self):
        """EXP-19: resale income on a LOB without cost of sales in the same quarter gives a warning."""
        self.Setup.create({'company_id': self.company.id, 'account_id': self.income_arr.id,
                           'in_scope': False, 'is_resale_income': True})
        order = self.make_order([(self.product_fixed_arr, 1, 9000.0, self.lob_arr)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.set_amounts(item, {DEC: 9000.0})
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Licence resale'})
        review = self.review_of(cycle, self.director_a)
        self.assertIn('no cost of sales', review.warning_text)
        cost = self.env['account.account'].search([
            ('company_ids', 'in', self.company.id), ('account_type', '=', 'expense_direct_cost')], limit=1)
        setup = self.Setup.create({'company_id': self.company.id, 'account_id': cost.id})
        setup.expense_ids.with_user(self.md).write({
            'pattern': 'fixed', 'amount': 6000.0, 'assumption': 'Vendor licence cost', 'lob_id': self.lob_arr.id})
        review.invalidate_recordset(['warning_text'])
        self.assertFalse(review.warning_text)
