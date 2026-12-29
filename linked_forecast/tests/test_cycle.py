from datetime import date, datetime

from freezegun import freeze_time

from odoo.tests import tagged

from .common import ForecastCommon


@tagged('post_install', '-at_install')
class TestCycle(ForecastCommon):
    """Monthly cycle, due date and reminders (CYC-01 to CYC-03, NFR-06, NFR-07)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.calendar = cls.company.resource_calendar_id
        cls.calendar.tz = 'Africa/Johannesburg'
        cls.order = cls.make_order([(cls.product_fixed, 1, 1000.0)])

    def _mails(self, review):
        return self.env['mail.mail'].sudo().search_count(
            [('model', '=', 'linked.forecast.review'), ('res_id', '=', review.id)])

    def test_due_date_moves_back_from_weekend(self):
        """Design check: 10 January 2027 is a Sunday, so the due date is Friday 8 January 2027."""
        self.assertEqual(self.Cycle._lf_due_date(self.company, date(2027, 1, 1)), date(2027, 1, 8))
        # 10 December 2026 is a Thursday and a working day.
        self.assertEqual(self.Cycle._lf_due_date(self.company, date(2026, 12, 1)), date(2026, 12, 10))

    def test_due_date_moves_back_from_public_holiday(self):
        self.env['resource.calendar.leaves'].create({
            'name': 'Company holiday', 'calendar_id': self.calendar.id, 'resource_id': False,
            'company_id': self.company.id,
            'date_from': datetime(2026, 12, 9, 22, 0, 0), 'date_to': datetime(2026, 12, 10, 21, 59, 59),
        })
        self.assertEqual(self.Cycle._lf_due_date(self.company, date(2026, 12, 1)), date(2026, 12, 9))

    def test_job_is_safe_to_repeat(self):
        with freeze_time('2026-12-01 06:00:00'):
            first = self.run_cycle()
            second = self.run_cycle()
        self.assertEqual(first, second)
        self.assertEqual(first.month, date(2026, 12, 1))
        self.assertEqual(first.cutoff_date, date(2026, 11, 30))
        self.assertEqual(first.date_due, date(2026, 12, 10))
        self.assertEqual(self.Cycle.search_count([('company_id', '=', self.company.id)]), 1)
        review = self.review_of(first, self.director_a)
        self.assertEqual(len(review), 1)
        self.assertEqual(len(review.item_ids), 1, 'One item per order, however often the job runs.')
        self.assertFalse(self.review_of(first, self.director_b), 'No review without open items.')

    def test_one_reminder_per_day(self):
        with freeze_time('2026-12-01 06:00:00'):
            cycle = self.run_cycle()
            review = self.review_of(cycle, self.director_a)
            self.assertEqual(self._mails(review), 1, 'Opening reminder.')
            self.run_cycle()
            self.assertEqual(self._mails(review), 1, 'One reminder per day.')
        with freeze_time('2026-12-02 06:00:00'):
            self.run_cycle()
            self.assertEqual(self._mails(review), 1, 'No reminder on day 2.')
        for day, expected in (('2026-12-05', 2), ('2026-12-08', 3), ('2026-12-10', 4)):
            with freeze_time('%s 06:00:00' % day):
                self.run_cycle()
                self.run_cycle()
                self.assertEqual(self._mails(review), expected, day)
        with freeze_time('2026-12-12 06:00:00'):
            self.run_cycle()
            self.assertEqual(self._mails(review), 4, 'Saturday after the due date: no reminder.')
        with freeze_time('2026-12-14 06:00:00'):
            self.run_cycle()
            self.assertEqual(self._mails(review), 5, 'Each working day after the due date.')
            self.assertTrue(review.is_overdue)

    def test_no_reminder_after_submission(self):
        with freeze_time('2026-12-01 06:00:00'):
            cycle = self.run_cycle()
            review = self.review_of(cycle, self.director_a)
            review.sudo().write({'state': 'submitted'})
        with freeze_time('2026-12-05 06:00:00'):
            self.run_cycle()
            self.assertEqual(self._mails(review), 1)

    def test_time_zone_decides_the_month(self):
        """NFR-07: 22:30 UTC on 30 November is already 1 December in Johannesburg."""
        moment = datetime(2026, 11, 30, 22, 30, 0)
        self.assertEqual(self.company._lf_today(moment), date(2026, 12, 1))
        self.calendar.tz = 'America/New_York'
        self.assertEqual(self.company._lf_today(moment), date(2026, 11, 30))

    def test_new_month_closes_the_previous_cycle(self):
        with freeze_time('2026-11-30 21:00:00'):
            november = self.run_cycle()
        self.assertEqual(november.month, date(2026, 11, 1))
        with freeze_time('2026-11-30 22:30:00'):
            december = self.run_cycle()
        self.assertEqual(december.month, date(2026, 12, 1))
        self.assertEqual(november.state, 'closed')
        self.assertEqual(december.state, 'open')
        self.assertEqual(self.review_of(december, self.director_a).state, 'draft')

    def test_disabled_company_is_skipped(self):
        self.company.lf_enabled = False
        with freeze_time('2026-12-01 06:00:00'):
            self.Cycle._cron_run()
        self.assertFalse(self.Cycle.search([('company_id', '=', self.company.id)]))
        self.company.lf_enabled = True
        with freeze_time('2026-12-01 06:00:00'):
            self.Cycle._cron_run()
        self.assertEqual(self.Cycle.search_count([('company_id', '=', self.company.id)]), 1)
