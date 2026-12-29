import base64
import io
from datetime import date

from freezegun import freeze_time

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)
HEADER = ['Date', 'Account', 'Partner', 'Reference', 'Project', 'LOB', 'Amount in currency', 'Currency',
          'ROE', 'Amount', 'Company', 'Name', 'I/E', 'Source']


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestFirstImport(ForecastCommon):
    """One-time import of the expense patterns of the August 2026 workbook (EXP-21, 7.6)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bank = cls.expense_account.copy({'name': 'Bank charges (test)', 'code': '600910'})
        cls.software = cls.expense_account.copy({'name': 'Software subscriptions (test)', 'code': '600920'})
        cls.Expense = cls.env['linked.forecast.expense']
        cls.months = [date(2026, m, 1) for m in (8, 9, 10, 11, 12)] + [JAN, FEB]

    def workbook(self):
        import openpyxl
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(HEADER)
        company = self.company.name
        currency = self.currency.name

        def row(month, account, partner, amount, ie='E', lob='PS', reference=None, company_name=company):
            sheet.append([month, account, partner, reference, None, lob, amount, currency, 1.0, amount,
                          company_name, 'FY27.08', ie, 'Forecast'])

        for month in self.months:
            row(month, '600910 Bank charges (test)', None, 1500.0)
            row(month, '600920 Software subscriptions (test)', self.vendor_b.name,
                15000.0 if month == DEC else 1500.0, lob='ARR')
            row(month, '400000 Product Sales', self.customer.name, -90000.0, ie='I')
        for month in (date(2026, 8, 1), date(2026, 11, 1), FEB):
            row(month, '600920 Software subscriptions (test)', self.vendor_a.name, 8450.0, reference='Quarterly')
        row(date(2026, 7, 1), '600910 Bank charges (test)', None, 999.0)  # an actual: before the first month
        row(JAN, '600920 Software subscriptions (test)', 'Vendor Nobody Knows', 100.0)
        row(JAN, '999999 No such account', None, 100.0)
        row(JAN, '600910 Bank charges (test)', None, 777.0, company_name='Another Company')
        buffer = io.BytesIO()
        book.save(buffer)
        return base64.b64encode(buffer.getvalue())

    def wizard(self, user=None, **values):
        values.setdefault('file', self.workbook())
        values.setdefault('filename', 'august-2026.xlsx')
        values.setdefault('company_id', self.company.id)
        return self.env['linked.forecast.import.patterns'].with_user(user or self.md).create(values)

    def test_test_run_saves_nothing(self):
        wizard = self.wizard()
        self.assertTrue(wizard.test_run, 'A test run is the default.')
        wizard.action_import()
        self.assertIn('Test run', wizard.result)
        self.assertIn('Expense lines prepared: 3', wizard.result)
        self.assertIn('Vendor Nobody Knows', wizard.result)
        self.assertIn('999999 No such account', wizard.result)
        self.assertFalse(self.Expense.search([('company_id', '=', self.company.id)]))
        self.assertFalse(self.company.lf_import_done)

    def test_import_creates_unconfirmed_lines_once(self):
        cycle = self.run_cycle()
        wizard = self.wizard(test_run=False)
        wizard.action_import()
        self.assertTrue(self.company.lf_import_done)
        lines = self.Expense.search([('company_id', '=', self.company.id)])
        self.assertEqual(len(lines), 3)
        self.assertEqual(set(lines.mapped('confirmed')), {False})
        self.assertEqual(set(lines.mapped('imported')), {True})

        bank = lines.filtered(lambda l: l.account_id == self.bank)
        self.assertEqual((bank.pattern, bank.amount, bank.lob_id, bank.level),
                         ('fixed', 1500.0, self.lob_ps, 'account'))
        quarterly = lines.filtered(lambda l: l.partner_id == self.vendor_a)
        self.assertEqual((quarterly.pattern, quarterly.amount, quarterly.interval_months, quarterly.start_month),
                         ('periodic', 8450.0, 3, date(2026, 8, 1)))
        self.assertEqual(quarterly.level, 'vendor', 'An account with vendors in the workbook is forecast by vendor.')
        monthly = lines.filtered(lambda l: l.partner_id == self.vendor_b)
        self.assertEqual((monthly.pattern, monthly.amount, monthly.lob_id), ('fixed', 1500.0, self.lob_arr))
        self.assertEqual({o.month: o.amount for o in monthly.override_ids}, {DEC: 15000.0})

        # The lines join the review of their owner and must be confirmed there.
        review = self.review_of(cycle, self.md)
        items = {item.expense_id: item for item in review.item_ids}
        self.assertEqual(set(items), set(lines))
        self.assertEqual({a.month: a.amount for a in items[quarterly].amount_ids}, {DEC: 0.0, JAN: 0.0, FEB: 8450.0})
        self.assertEqual({a.month: a.amount for a in items[monthly].amount_ids},
                         {DEC: 15000.0, JAN: 1500.0, FEB: 1500.0})
        self.assertIn('Imported line', items[bank].issues)
        with self.assertRaises(UserError):
            review.with_user(self.md).action_submit()
        review.item_ids.with_user(self.md).action_expense_accept()
        self.assertEqual(set(lines.mapped('confirmed')), {True})
        review.with_user(self.md).action_submit()
        self.assertEqual(review.state, 'submitted')

        # The import can be run once; a test run stays possible.
        with self.assertRaises(UserError):
            self.wizard(test_run=False).action_import()
        self.wizard().action_import()
        event = self.env['linked.forecast.event'].search([('action', '=', 'first_import')])
        self.assertEqual(len(event), 1)

    def real_layout(self):
        """A workbook in the layout received on 29 December 2026: an Odoo export with actuals and forecast rows."""
        import openpyxl
        book = openpyxl.Workbook()
        notes = book.active
        notes.title = 'Notes'
        notes.append(['Sum of Items/Amount', 'Column Labels'])
        sheet = book.create_sheet('Sheet1')
        sheet.append(['Items/Date', 'Journal', 'Transaction Ref', 'Items/Account', 'Partner', 'Reference', 'Project',
                      'LOB', 'Amount in Currency', 'Currency', 'Items/Amount', 'Company', 'Name', 'I/E', 'Qty',
                      'Rate', 'Value', 'ROE', 'Amt Curr', 'Assumptions'])
        currency = self.currency.name

        def actual(day, account, partner, amount):
            sheet.append([day, 'Vendor Bills', 'BILL/1', account, partner, 'INV 1', None, 'PS', amount, currency,
                          amount, None, None, None, None, None, None, None, None, None])

        def forecast(month, account, partner, amount, marker='E', note=None):
            sheet.append([month, None, None, account, partner, None, None, None, amount, currency, amount,
                          None, None, marker, 1, amount, amount, 1, amount, note])

        # The row that carries the version name and the company.
        sheet.append([date(2026, 3, 1), None, None, '600910 Bank charges (test)', None, None, None, None, 0,
                      currency, 0, self.company.name, 'FY27.09', 'E', None, None, None, None, None, None])
        for month in (9, 10, 11):
            actual(date(2026, month, 17), '600910 Bank charges (test)', None, 1234.56)
            actual(date(2026, month, 25), '600920 Software subscriptions (test)', self.vendor_a.name, 800.0)
        for month in (DEC, JAN, FEB):
            forecast(month, '600910 Bank charges (test)', None, 1500.0, note='Average of three months')
            forecast(month, '400000 Product Sales', self.customer.name, -90000.0, marker='I')
        for month in (DEC, JAN):
            forecast(month, '600920 Software subscriptions (test)', self.vendor_a.name, 800.0, note='Ends in January')
        older = book.create_sheet('FY27.05 Source')
        older.append(['Items/Date', 'Journal', 'Transaction Ref', 'Items/Account', 'Partner', 'Reference', 'Project',
                      'LOB', 'Amount in Currency', 'Currency', 'Items/Amount', 'I/E', 'Type'])
        older.append([date(2026, 7, 14), 'Vendor Bills', 'BILL/2', '600910 Bank charges (test)', None, None, None,
                      None, 999.0, currency, 999.0, None, 'Actual'])
        for month in self.months:
            older.append([month, None, None, '600910 Bank charges (test)', None, None, None, None, 1400.0,
                          currency, 1400.0, 'E', 'Budget'])
        buffer = io.BytesIO()
        book.save(buffer)
        return base64.b64encode(buffer.getvalue())

    def test_layout_of_the_real_workbook(self):
        """EXP-21: headings with the prefix Items/, actual rows with a journal, and a choice of sheet."""
        self.run_cycle()
        # The workbook holds two versions. The import runs once, so the sheet is never guessed.
        with self.assertRaises(UserError) as refused:
            self.wizard(file=self.real_layout()).action_import()
        self.assertIn('Sheet1, FY27.05 Source', str(refused.exception))
        with self.assertRaises(UserError):
            self.wizard(file=self.real_layout(), test_run=False).action_import()
        self.assertFalse(self.company.lf_import_done)
        wizard = self.wizard(file=self.real_layout(), sheet_name='Sheet1')
        wizard.action_import()
        self.assertIn('Sheet read: Sheet1', wizard.result)
        self.assertIn('Forecast months read: Dec 2026, Jan 2027, Feb 2027', wizard.result)
        self.assertIn('Expense lines prepared: 2', wizard.result)
        self.assertNotIn('not matched', wizard.result)

        with self.assertRaises(UserError):
            self.wizard(file=self.real_layout(), sheet_name='No such sheet').action_import()
        older = self.wizard(file=self.real_layout(), sheet_name='fy27.05 source')
        older.action_import()
        self.assertIn('Sheet read: FY27.05 Source', older.result)
        self.assertIn('Forecast months read: Aug 2026, Sep 2026', older.result)
        self.assertIn('Expense lines prepared: 1', older.result)

        self.wizard(file=self.real_layout(), sheet_name='Sheet1', test_run=False).action_import()
        lines = self.Expense.search([('company_id', '=', self.company.id)])
        bank = lines.filtered(lambda l: l.account_id == self.bank)
        self.assertEqual((bank.pattern, bank.amount), ('fixed', 1500.0), 'Actual rows are not read as forecast.')
        self.assertIn('Average of three months', bank.assumption)
        software = lines.filtered(lambda l: l.partner_id == self.vendor_a)
        self.assertEqual((software.pattern, software.amount), ('fixed', 800.0))
        self.assertEqual({o.month: o.amount for o in software.override_ids}, {FEB: 0.0},
                         'An amount that stops is a fixed amount with a nil month.')
        self.assertIn('Ends in January', software.assumption)

    def test_only_a_managing_director_imports(self):
        with self.assertRaises(AccessError):
            self.wizard(user=self.director_a).action_import()

    def test_unreadable_file(self):
        wizard = self.wizard(file=base64.b64encode(b'not a workbook'))
        with self.assertRaises(UserError):
            wizard.action_import()
