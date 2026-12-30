"""Cases taken from the read-only design checks on the staging copy (build step 1).

The copy holds LOB and project in one analytic distribution key on almost
every order line, open milestones without a date, and companies whose
financial years end in February, March and December.
"""
from datetime import date
from unittest.mock import patch

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, tagged

from ..models.res_company import COMPLETED_FIELD_DOMAIN
from ..services import order_figures
from .common import ForecastCommon

DEC, JAN, FEB, MAR = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1)
CUTOFF = date(2026, 11, 30)


class FindingsCommon(ForecastCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Budget = cls.env['linked.forecast.budget']
        cls.rent = cls.expense_account.copy({'name': 'Rent (test)', 'code': '600940'})

    def submit(self, cycle, user):
        review = self.review_of(cycle, user)
        for item in review.item_ids.filtered(lambda i: i.kind == 'expense' and not i.expense_response):
            item.with_user(user).action_expense_accept()
        review.with_user(user).action_submit()


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestCombinedAnalyticKeys(FindingsCommon):
    """DC-04: LOB and project are held together in one key of the analytic distribution."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Analytic = cls.env['account.analytic.account']
        project_plan = cls.env['account.analytic.plan'].create({'name': 'Project (test)'})
        expense_plan = cls.env['account.analytic.plan'].create({'name': 'Expense (test)'})
        cls.project_account = Analytic.create({'name': 'Client project', 'plan_id': project_plan.id})
        cls.other_account = Analytic.create({'name': 'Travel', 'plan_id': expense_plan.id})
        cls.project = cls.env['project.project'].create({
            'name': 'Client project', 'account_id': cls.project_account.id})

    def key(self, *accounts):
        return ','.join(str(account.id) for account in accounts)

    def test_order_line_with_lob_and_project_in_one_key(self):
        """FCT-14, BR-09: the LOB is found in a key that also holds a project account."""
        order = self.make_order([(self.product_fixed, 1, 100000.0), (self.product_fixed_arr, 1, 40000.0)])
        order.order_line[0].analytic_distribution = {self.key(self.project_account, self.lob_ps): 100}
        order.order_line[1].analytic_distribution = {
            self.key(self.lob_arr, self.project_account): 75, self.key(self.project_account, self.lob_ps): 25}
        figures = order_figures.compute(self.env, order, CUTOFF)[order.id]
        self.assertFalse(figures['missing_lob'])
        groups = {g['key']: g['remaining'] for g in order_figures.groups_for_split(figures)}
        self.assertEqual(groups, {
            (self.income_ps.id, self.lob_ps.id, False): 100000.0,
            (self.income_arr.id, self.lob_arr.id, False): 30000.0,
            (self.income_arr.id, self.lob_ps.id, False): 10000.0,
        })
        # A key with a project only: the line has no LOB and is flagged.
        order.order_line[0].analytic_distribution = {self.key(self.project_account): 100}
        self.assertTrue(order_figures.compute(self.env, order, CUTOFF)[order.id]['missing_lob'])

    def test_actuals_with_lob_and_project_in_one_key(self):
        """BUD-02, BR-14: a posting keeps its LOB and its project; the LOB used most is proposed."""
        shares = self.Budget._lf_analytic_shares(
            {self.key(self.project_account, self.lob_ps, self.other_account): 60,
             self.key(self.lob_arr, self.project_account): 40},
            {self.lob_ps.id, self.lob_arr.id, self.lob_general.id}, {self.project_account.id: self.project.id})
        self.assertEqual(dict(shares), {(self.lob_ps.id, self.project.id): 60, (self.lob_arr.id, self.project.id): 40})

        for month, amount in ((9, 9000.0), (10, 9000.0), (11, 9000.01)):
            move = self.post_expense(self.rent, amount, date(2026, month, 5), partner=self.vendor_a)
            move.line_ids.filtered(lambda l: l.account_id == self.rent).analytic_distribution = {
                self.key(self.project_account, self.lob_ps, self.other_account): 60,
                self.key(self.lob_arr, self.project_account): 40}
        cycle = self.run_cycle()
        line = self.env['linked.forecast.expense'].search([('account_id', '=', self.rent.id)])
        self.assertEqual(line.lob_id, self.lob_ps, 'The LOB with the highest value is proposed.')
        self.submit(cycle, self.md)
        self.submit(cycle, self.director_a)
        self.submit(cycle, self.director_b)
        budget = self.Budget.with_user(self.md)._lf_generate(
            self.company, date(2026, 3, 1), date(2027, 2, 28), cycle)
        rows = budget.line_ids.filtered(lambda l: l.account_id == self.rent and l.source == 'actual')
        self.assertEqual(set(rows.mapped('project_id')), {self.project})
        november = {row.lob_id: row.amount for row in rows if row.date == date(2026, 11, 1)}
        self.assertEqual(november, {self.lob_ps: 5400.01, self.lob_arr: 3600.0})
        self.assertAlmostEqual(sum(rows.mapped('amount')), 27000.01, places=2)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestMilestoneWithoutDate(FindingsCommon):
    """DC-06: some open milestones on the staging copy have no date."""

    def test_milestone_without_a_date(self):
        """FCT-12, FCT-13: it is proposed in the review month; a date entered by the director is written to Odoo."""
        order = self.make_order([(self.product_milestone, 1, 80000.0)])
        project = self.env['project.project'].create({'name': 'Undated milestones', 'allow_milestones': True})
        milestone = self.env['project.milestone'].create({
            'name': 'Go-live', 'project_id': project.id, 'sale_line_id': order.order_line.id,
            'quantity_percentage': 1.0})
        self.assertFalse(milestone.deadline)
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        row = item.amount_ids.filtered(lambda a: a.milestone_id == milestone)
        self.assertEqual((row.month, row.amount, row.milestone_date), (DEC, 80000.0, False))
        row.with_user(self.director_a).write({'milestone_date': '2027-02-15'})
        self.assertEqual(milestone.deadline, date(2027, 2, 15))
        self.assertEqual(row.month, FEB)
        event = self.env['linked.forecast.event'].search([('action', '=', 'milestone_date')])
        self.assertEqual((event.old_value or '', event.new_value), ('', '2027-02-15'))
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Per milestone plan'})
        self.assertTrue(item.done, item.issues)


class YearEndCommon(FindingsCommon):
    LAST_MONTH, LAST_DAY = '2', 28

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.write({'fiscalyear_last_month': cls.LAST_MONTH, 'fiscalyear_last_day': cls.LAST_DAY})
        for month in (9, 10, 11):
            cls.post_expense(cls.rent, 12000.0, date(2026, month, 5), partner=cls.vendor_a, lob=cls.lob_general)
        cls.order = cls.make_order([(cls.product_fixed, 1, 100000.0)])

    def run_year(self):
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, self.order)
        self.set_amounts(item, {DEC: 20000.0, JAN: 20000.0, FEB: 20000.0, MAR: 20000.0, date(2027, 4, 1): 20000.0})
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Per plan'})
        self.assertTrue(item.done, item.issues)
        expense = self.env['linked.forecast.expense'].search([('account_id', '=', self.rent.id)])
        expense_item = self.item_of(cycle, self.md, expense)
        for user in (self.director_a, self.director_b, self.md):
            self.submit(cycle, user)
        return cycle, expense_item

    def income(self, budget):
        return {l.date: l.amount for l in budget.line_ids if l.account_id == self.income_ps and l.source != 'actual'}


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestDecemberYearEnd(YearEndCommon):
    """A company whose financial year ends on 31 December, reviewed in December."""
    LAST_MONTH, LAST_DAY = '12', 31

    def test_december_year_end(self):
        """BR-07, BR-17, CYC-10: the last month of the year is the only month left; the new year is opened separately."""
        year = self.company._lf_fiscal_year(date(2026, 12, 3))
        self.assertEqual(year, (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(self.company._lf_expense_horizon(DEC), date(2026, 12, 31))
        cycle, expense_item = self.run_year()
        self.assertEqual(expense_item.amount_ids.mapped('month'), [DEC])
        budget = self.Budget.with_user(self.md)._lf_generate(self.company, year[0], year[1], cycle)
        self.assertEqual(budget.name, 'FY26.12')
        self.assertEqual(self.income(budget), {DEC: -20000.0})
        self.assertFalse(budget.line_ids.filtered(lambda l: l.date > year[1]))
        rent = budget.line_ids.filtered(lambda l: l.account_id == self.rent)
        self.assertEqual({l.date: (l.source, l.amount) for l in rent}, {
            date(2026, 9, 1): ('actual', 12000.0), date(2026, 10, 1): ('actual', 12000.0),
            date(2026, 11, 1): ('actual', 12000.0), DEC: ('forecast', 12000.0)})
        # The next year, January to December 2027, is opened by the Managing Director.
        self.company.with_user(self.md).action_lf_open_new_year()
        self.assertEqual(self.company.lf_new_year_open_to, date(2027, 12, 31))
        self.assertEqual(len(expense_item.amount_ids), 1, 'A submitted review is not changed.')
        self.review_of(cycle, self.md).with_user(self.md)._lf_reopen('New-year forecast')
        self.assertEqual(len(expense_item.amount_ids), 13)
        self.assertEqual(max(expense_item.amount_ids.mapped('month')), date(2027, 12, 1))


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestMarchYearEnd(YearEndCommon):
    """A company whose financial year ends on 31 March."""
    LAST_MONTH, LAST_DAY = '3', 31

    def test_march_year_end(self):
        """BR-07, BR-17: forecast to March; the version is named after the year that ends in 2027."""
        year = self.company._lf_fiscal_year(date(2026, 12, 3))
        self.assertEqual(year, (date(2026, 4, 1), date(2027, 3, 31)))
        self.assertEqual(self.company._lf_expense_horizon(DEC), date(2027, 3, 31))
        cycle, expense_item = self.run_year()
        self.assertEqual(expense_item.amount_ids.mapped('month'), [DEC, JAN, FEB, MAR])
        budget = self.Budget.with_user(self.md)._lf_generate(self.company, year[0], year[1], cycle)
        self.assertEqual(budget.name, 'FY27.12')
        self.assertEqual(self.income(budget), {DEC: -20000.0, JAN: -20000.0, FEB: -20000.0, MAR: -20000.0})
        self.assertFalse(budget.line_ids.filtered(lambda l: l.date > year[1]))


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestEnterpriseBuild(FindingsCommon):
    """Found by the first build on Odoo Enterprise (Odoo.sh, 29 December 2026)."""

    def test_financial_year_without_accounting_rights(self):
        """Enterprise keeps financial years in records that a forecast user may not read."""
        Company = type(self.env['res.company'])
        original = Company.compute_fiscalyear_dates
        elevated = []

        def spy(company, day):
            elevated.append(company.env.su)
            return original(company, day)

        with patch.object(Company, 'compute_fiscalyear_dates', spy):
            for user in (self.director_a, self.md):
                year = self.company.with_user(user)._lf_fiscal_year(date(2026, 12, 3))
                self.assertEqual(year, (date(2026, 3, 1), date(2027, 2, 28)))
        self.assertEqual(elevated, [True, True])


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestSeveralCompanies(FindingsCommon):
    """All three companies are in scope (system owner, 29 December 2026).

    One run of the scheduled job serves companies with different financial
    year ends; a director sees a review for each company the director works in.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_data = cls.setup_other_company(name='Year end December (test)')
        cls.other = cls.other_data['company']
        cls.other.write({
            'fiscalyear_last_month': '12', 'fiscalyear_last_day': 31,
            'lf_enabled': True, 'lf_completed_field_id': cls.company.lf_completed_field_id.id,
            'lf_lob_plan_id': cls.plan.id, 'lf_default_lob_id': cls.lob_general.id,
            'lf_default_md_id': cls.md.id, 'lf_average_months': 3,
        })
        # Director A and the Managing Director work in both companies; director B in the first only.
        (cls.director_a | cls.md).write({'company_ids': [Command.link(cls.other.id)]})
        cls.env.user.write({'company_ids': [Command.link(cls.other.id)]})
        cls.order = cls.make_order([(cls.product_fixed, 1, 50000.0)])
        cls.order_b = cls.make_order([(cls.product_fixed, 1, 30000.0)], user=cls.director_b)
        cls.other_order = cls.env['sale.order'].with_company(cls.other).create({
            'partner_id': cls.customer.id, 'user_id': cls.director_a.id, 'company_id': cls.other.id,
            'order_line': [Command.create({
                'product_id': cls.product_fixed.id, 'product_uom_qty': 1, 'price_unit': 70000.0,
                'tax_ids': False, 'analytic_distribution': {str(cls.lob_ps.id): 100},
            })],
        })
        cls.other_order.action_confirm()

    def test_one_job_run_serves_every_company(self):
        self.Cycle.sudo()._cron_run()
        self.assertFalse(self.env['linked.forecast.event'].sudo().search([('action', '=', 'job_error')]).mapped('note'))
        cycles = self.Cycle.sudo().search([('company_id', 'in', (self.company | self.other).ids)])
        self.assertEqual(len(cycles), 2)
        first = cycles.filtered(lambda c: c.company_id == self.company)
        second = cycles - first
        # Each company forecasts to the end of its own financial year.
        self.assertEqual(self.company._lf_fiscal_year(DEC)[1], date(2027, 2, 28))
        self.assertEqual(self.other._lf_fiscal_year(DEC)[1], date(2026, 12, 31))
        # A review holds the orders of its own company only.
        self.assertEqual(self.review_of(first, self.director_a).item_ids.order_id, self.order)
        self.assertEqual(self.review_of(second, self.director_a).item_ids.order_id, self.other_order)
        self.assertEqual(self.review_of(first, self.director_b).item_ids.order_id, self.order_b)
        self.assertFalse(self.review_of(second, self.director_b))
        other_item = self.review_of(second, self.director_a).item_ids
        self.assertEqual((other_item.company_id, other_item.order_value), (self.other, 70000.0))

    def test_a_director_sees_own_companies_only(self):
        self.Cycle.sudo()._cron_run()
        both = (self.company | self.other).ids
        seen_by_b = self.Item.with_user(self.director_b).search([])
        self.assertEqual((seen_by_b.company_id, seen_by_b.order_id), (self.company, self.order_b))
        other_item = self.Item.sudo().search([('order_id', '=', self.other_order.id)])
        with self.assertRaises(AccessError):
            other_item.with_user(self.director_b).read(['order_value'])
        seen_by_a = self.Item.with_user(self.director_a).with_context(allowed_company_ids=both).search([])
        self.assertEqual(seen_by_a.order_id, self.order | self.other_order)
        # The Managing Director sees every review of both companies.
        seen_by_md = self.Item.with_user(self.md).with_context(allowed_company_ids=both).search(
            [('order_id', '!=', False)])
        self.assertEqual(seen_by_md.order_id, self.order | self.order_b | self.other_order)

    def test_forecast_in_the_second_company(self):
        """The company with the December year end has December as its only month left."""
        self.Cycle.sudo()._cron_run()
        second = self.Cycle.sudo().search([('company_id', '=', self.other.id)])
        item = self.review_of(second, self.director_a).item_ids.with_company(self.other)
        self.set_amounts(item, {DEC: 70000.0})
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Invoice on delivery'})
        self.assertTrue(item.done, item.issues)
        self.assertEqual(item.total_forecast, 70000.0)

    def test_company_without_a_workbook_starts_from_the_average(self):
        """No first import for this company (system owner, 29 December 2026).

        Its expense lines are proposed from the average of posted actuals, to
        the end of its own financial year.
        """
        data = self.other_data
        account = data['default_account_expense']
        for amount, day in ((3000.0, '2026-09-15'), (6000.0, '2026-10-15'), (9000.0, '2026-11-15')):
            self.env['account.move'].with_company(self.other).create({
                'move_type': 'entry', 'date': day, 'journal_id': data['default_journal_misc'].id,
                'line_ids': [
                    Command.create({'account_id': account.id, 'debit': amount}),
                    Command.create({'account_id': data['default_account_payable'].id, 'credit': amount}),
                ],
            }).action_post()
        self.Cycle.sudo()._cron_run()
        second = self.Cycle.sudo().search([('company_id', '=', self.other.id)])
        self.assertFalse(self.other.lf_import_done)
        line = self.env['linked.forecast.expense'].sudo().search(
            [('company_id', '=', self.other.id), ('account_id', '=', account.id)])
        self.assertEqual((len(line), line.pattern, line.average), (1, 'average', 6000.0))
        self.assertEqual(line.owner_id, self.md)
        item = self.item_of(second, self.md, line)
        self.assertEqual({a.month: a.amount for a in item.amount_ids}, {DEC: 6000.0})
        # The first company is not affected: it holds no line on that account.
        self.assertFalse(self.env['linked.forecast.expense'].sudo().search(
            [('company_id', '=', self.company.id), ('account_id', '=', account.id)]))


@tagged('post_install', '-at_install')
class TestCompletedFieldSetting(FindingsCommon):
    """Found when the settings were entered on the staging build: the selector of the
    completed field offered the fields of every model."""

    def test_settings_screen_offers_sales_order_fields_only(self):
        from odoo.fields import Domain
        Settings = self.env['res.config.settings']
        field = Settings._fields['lf_completed_field_id']
        self.assertEqual(field.domain, COMPLETED_FIELD_DOMAIN)
        self.assertEqual(self.env['res.company']._fields['lf_completed_field_id'].domain, COMPLETED_FIELD_DOMAIN)
        # The view sent to the browser carries the restriction.
        described = Settings.fields_get(['lf_completed_field_id'])['lf_completed_field_id']
        self.assertEqual(described['domain'], COMPLETED_FIELD_DOMAIN)
        offered = self.env['ir.model.fields'].search(Domain(eval(COMPLETED_FIELD_DOMAIN)))  # noqa: S307 constant
        self.assertTrue(offered)
        self.assertEqual(set(offered.mapped('model')), {'sale.order'})
        self.assertLessEqual(set(offered.mapped('ttype')), {'boolean', 'selection'})
        self.assertIn(self.company.lf_completed_field_id, offered)

    def test_company_refuses_a_field_of_another_model(self):
        Fields = self.env['ir.model.fields']
        wrong_model = Fields._get('res.partner', 'active')
        wrong_type = Fields._get('sale.order', 'name')
        not_stored = Fields.search([('model', '=', 'sale.order'), ('ttype', '=', 'boolean'), ('store', '=', False)], limit=1)
        for wrong in (wrong_model, wrong_type, not_stored):
            if not wrong:
                continue
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.company.lf_completed_field_id = wrong
        good = self.company.lf_completed_field_id
        self.company.lf_completed_field_id = False
        self.company.lf_completed_field_id = good


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestCompanySettingsScreen(FindingsCommon):
    """Found on the staging build: the general Settings screen saves the settings of every
    app together, so it could not be saved for a company in which a required setting of
    another app was empty. The Forecasting settings have a screen of their own."""

    FORM = 'linked_forecast.view_company_forecast_form'

    def test_settings_are_saved_on_the_company_screen(self):
        company = self.company
        with Form(company, view=self.FORM) as form:
            form.lf_average_months = 4
            form.lf_exchange_tolerance = 0.5
            form.lf_enabled = False
        self.assertEqual(company.lf_average_months, 4)
        self.assertEqual(company.lf_exchange_tolerance, 0.5)
        self.assertFalse(company.lf_enabled)
        with Form(company, view=self.FORM) as form:
            form.lf_enabled = True
            form.lf_default_lob_id = self.lob_ps
        self.assertTrue(company.lf_enabled)
        self.assertEqual(company.lf_default_lob_id, self.lob_ps)
        # Every setting of the Forecasting block of the general Settings screen is offered.
        arch = self.env.ref(self.FORM).arch
        for name in ('lf_enabled', 'lf_default_md_id', 'lf_completed_field_id', 'lf_completed_value',
                     'lf_lob_plan_id', 'lf_exchange_tolerance', 'lf_average_months', 'lf_default_lob_id',
                     'lf_new_year_open_to'):
            self.assertIn('name="%s"' % name, arch)

    def test_menu_opens_the_company_screen(self):
        action = self.env.ref('linked_forecast.menu_config_settings').action
        self.assertEqual(action._name, 'ir.actions.act_window')
        self.assertEqual(action.res_model, 'res.company')
        self.assertEqual(action.view_ids.mapped('view_id'), self.env.ref(
            'linked_forecast.view_company_forecast_list') + self.env.ref(self.FORM))
        # The standard company screens stay the default ones.
        Company = self.env['res.company']
        self.assertNotEqual(Company.get_view(view_type='form')['id'], self.env.ref(self.FORM).id)
        self.assertNotEqual(Company.get_view(view_type='list')['id'],
                            self.env.ref('linked_forecast.view_company_forecast_list').id)

    def test_general_lob_must_belong_to_the_plan_and_the_company(self):
        Analytic = self.env['account.analytic.account']
        other_plan = self.env['account.analytic.plan'].create({'name': 'Other plan (test)'})
        outside = Analytic.create({'name': 'Outside', 'plan_id': other_plan.id, 'company_id': False})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.company.lf_default_lob_id = outside
        other_company = self.env['res.company'].create({'name': 'Other company (test)'})
        foreign = Analytic.create({'name': 'Foreign', 'plan_id': self.plan.id, 'company_id': other_company.id})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.company.lf_default_lob_id = foreign
        self.company.lf_default_lob_id = self.lob_general


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestInvoiceInAnotherCurrency(FindingsCommon):
    """Found on the staging build: an order in the company currency, invoiced in a foreign
    currency before that day's rate was loaded. The app converted the invoice again at the
    later rate and showed an amount that differed from the books."""

    def test_invoiced_amount_is_the_amount_booked(self):
        currency = self.env['res.currency'].create({'name': 'ZZT', 'symbol': 'Zt', 'rounding': 0.01})
        Rate = self.env['res.currency.rate']
        Rate.create({'currency_id': currency.id, 'company_id': self.company.id, 'name': '2026-11-01', 'rate': 0.5})
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        move = order._create_invoices()
        move.write({'currency_id': currency.id, 'invoice_date': date(2026, 11, 10), 'date': date(2026, 11, 10)})
        move.invoice_line_ids.write({'quantity': 0.25, 'price_unit': 4000.0})
        move.action_post()
        line = move.invoice_line_ids
        self.assertEqual(line.currency_id, currency)
        self.assertEqual(-line.balance, 2000.0)
        Rate.create({'currency_id': currency.id, 'company_id': self.company.id, 'name': '2026-11-10', 'rate': 0.4})
        figures = order_figures.compute(self.env, order, CUTOFF)[order.id]
        self.assertEqual(figures['invoiced_cutoff'], 2000.0)
        self.assertEqual(figures['remaining'], 98000.0)
        refund = move._reverse_moves([{'date': date(2026, 11, 20), 'invoice_date': date(2026, 11, 20)}])
        refund.action_post()
        figures = order_figures.compute(self.env, order, CUTOFF)[order.id]
        self.assertEqual(figures['invoiced_cutoff'], -500.0)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestExchangeDifference(FindingsCommon):
    """Found on the staging build: a line invoiced in full by quantity, in another currency
    than the order, was booked slightly below the line value. That value will never be
    invoiced, yet the order stayed under "not fully invoiced". Within the tolerance of the
    company it is an exchange difference and not remaining value."""

    CLOSE = 'Close the order, or forecast further billing.'
    FORECAST = 'Forecast the remaining value, record a nil forecast, or close the order.'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # One unit of the other currency is two units of the company currency.
        cls.other_currency = cls.env['res.currency'].create({'name': 'ZZT', 'symbol': 'Zt', 'rounding': 0.01})
        cls.env['res.currency.rate'].create({
            'currency_id': cls.other_currency.id, 'company_id': cls.company.id, 'name': '2026-11-01', 'rate': 0.5})

    def invoice_in_full(self, order, prices, currency=None):
        """Invoice the order lines in full by quantity at the given unit prices; ``None`` leaves a line out."""
        move = order._create_invoices()
        move.write({'currency_id': (currency or self.other_currency).id,
                    'invoice_date': date(2026, 11, 10), 'date': date(2026, 11, 10)})
        for inv_line, price in zip(move.invoice_line_ids, prices):
            if price is None:
                inv_line.unlink()
            else:
                inv_line.write({'quantity': inv_line.sale_line_ids.product_uom_qty, 'price_unit': price})
        move.action_post()
        return move

    def figures(self, order):
        return order_figures.compute(self.env, order, CUTOFF)[order.id]

    def test_value_that_will_not_be_invoiced_is_not_remaining_value(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        move = self.invoice_in_full(order, [49990.0])
        self.assertEqual(-move.invoice_line_ids.balance, 99980.0)
        self.assertEqual(self.company.lf_exchange_tolerance, 1.0)
        figures = self.figures(order)
        self.assertEqual(figures['invoiced_cutoff'], 99980.0)
        self.assertEqual(figures['exchange_difference'], 20.0)
        self.assertEqual(figures['remaining'], 0.0)
        self.assertFalse(figures['is_overbilled'])
        self.assertEqual([line['remaining'] for line in figures['lines']], [0.0])

    def test_review_follows_the_tolerance(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(order, [49990.0])
        # Without a tolerance the order has value to forecast.
        self.company.lf_exchange_tolerance = 0.0
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual((item.step, item.remaining, item.exchange_difference), (4, 20.0, 0.0))
        self.assertEqual(item._lf_issues(), [self.FORECAST])
        # With the tolerance, the next refresh of the review leaves nothing to forecast.
        self.company.lf_exchange_tolerance = 1.0
        item.review_id.sudo()._lf_refresh()
        self.assertEqual((item.step, item.remaining, item.exchange_difference), (5, 0.0, 20.0))
        self.assertEqual(item.invoiced_cutoff, 99980.0)
        self.assertEqual(item.difference, 0.0)
        self.assertEqual(item._lf_issues(), [self.CLOSE])
        item.order_response = 'nil'
        self.assertIn('A nil forecast applies only where value remains.', ' '.join(item._lf_issues()))

    def test_new_review_places_the_order_under_fully_invoiced(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(order, [49990.0])
        item = self.item_of(self.run_cycle(), self.director_a, order)
        self.assertEqual((item.step, item.remaining, item.exchange_difference), (5, 0.0, 20.0))
        self.assertEqual(item._lf_issues(), [self.CLOSE])

    def test_limit_of_the_tolerance(self):
        inside = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(inside, [49500.0])
        figures = self.figures(inside)
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (1000.0, 0.0))
        outside = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(outside, [49499.99])
        figures = self.figures(outside)
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (0.0, 1000.02))
        self.company.lf_exchange_tolerance = 0.0
        figures = self.figures(inside)
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (0.0, 1000.0))

    def test_invoice_in_the_order_currency_is_not_covered(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(order, [99980.0], currency=self.company.currency_id)
        figures = self.figures(order)
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (0.0, 20.0))

    def test_line_not_invoiced_in_full_is_not_covered(self):
        order = self.make_order([(self.product_fixed, 4, 25000.0)])
        move = order._create_invoices()
        move.write({'currency_id': self.other_currency.id,
                    'invoice_date': date(2026, 11, 10), 'date': date(2026, 11, 10)})
        move.invoice_line_ids.write({'quantity': 3, 'price_unit': 16660.0})
        move.action_post()
        figures = self.figures(order)
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (0.0, 40.0))

    def test_other_lines_of_the_order_keep_their_remaining_value(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0), (self.product_fixed, 1, 40000.0)])
        self.invoice_in_full(order, [49990.0, None])
        figures = self.figures(order)
        self.assertEqual(figures['order_value'], 140000.0)
        self.assertEqual(figures['invoiced_cutoff'], 99980.0)
        self.assertEqual(figures['exchange_difference'], 20.0)
        self.assertEqual(figures['remaining'], 40000.0)
        self.assertEqual(sum(group['remaining'] for group in order_figures.groups_for_split(figures)), 40000.0)
        item = self.item_of(self.run_cycle(), self.director_a, order)
        self.assertEqual((item.step, item.remaining), (4, 40000.0))

    def test_invoiced_above_the_order_value_stays_overbilled(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice_in_full(order, [50010.0])
        figures = self.figures(order)
        self.assertTrue(figures['is_overbilled'])
        self.assertEqual((figures['exchange_difference'], figures['remaining']), (0.0, -20.0))

    def test_tolerance_is_between_nil_and_five_per_cent(self):
        for wrong in (-0.1, 5.01):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.company.lf_exchange_tolerance = wrong
        self.company.lf_exchange_tolerance = 5.0
