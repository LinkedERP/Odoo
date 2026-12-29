from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ForecastCommon


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestAccess(ForecastCommon):
    """Roles, ownership and protection of calculated data (ACC-01 to ACC-06, NFR-03, NFR-04)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.order_a = cls.make_order([(cls.product_fixed, 1, 60000.0)])
        cls.invoice(cls.order_a, '2026-11-10', quantities={cls.product_fixed: 0.5})
        cls.quote_b = cls.make_order([(cls.product_fixed, 1, 5000.0)], user=cls.director_b,
                                     confirm=False, validity='2027-03-31')
        cls.cycle = cls.run_cycle()
        cls.item_a = cls.item_of(cls.cycle, cls.director_a, cls.order_a)
        cls.item_b = cls.item_of(cls.cycle, cls.director_b, cls.quote_b)

    def test_director_sees_only_own_records(self):
        Review = self.env['linked.forecast.review']
        Item = self.env['linked.forecast.item']
        self.assertEqual(Review.with_user(self.director_a).search([]).user_id, self.director_a)
        self.assertEqual(Item.with_user(self.director_a).search([]), self.item_a)
        self.assertEqual(Item.with_user(self.director_b).search([]), self.item_b)
        self.assertEqual(Item.with_user(self.md).search([('cycle_id', '=', self.cycle.id)]),
                         self.item_a | self.item_b)
        with self.assertRaises(AccessError):
            self.item_b.with_user(self.director_a).read(['order_value'])
        with self.assertRaises(AccessError):
            self.item_b.with_user(self.director_a).write({'comment': 'Not mine'})
        with self.assertRaises(AccessError):
            self.item_b.with_user(self.director_a).action_quote_include()
        with self.assertRaises(AccessError):
            self.item_b.review_id.with_user(self.director_a).action_submit()

    def test_search_grouping_and_export_show_only_own_records(self):
        """ACC-02: the restriction holds on search, name search, grouping and export."""
        Item = self.env['linked.forecast.item'].with_user(self.director_a)
        self.assertEqual(Item.search_count([]), 1)
        self.assertEqual(Item.search_count([('name', '=', self.quote_b.name)]), 0)
        self.assertFalse(Item.name_search(self.quote_b.name))
        groups = Item.formatted_read_group([], groupby=['owner_id'], aggregates=['__count', 'order_value:sum'])
        self.assertEqual([(g['owner_id'][0], g['__count']) for g in groups], [(self.director_a.id, 1)])
        self.assertEqual(groups[0]['order_value:sum'], 60000.0)
        # Export is a separate Odoo permission ("Access to export feature"); the app does not grant it.
        with self.assertRaises(UserError):
            Item.search([]).export_data(['name', 'order_value'])
        self.director_a.group_ids = [Command.link(self.env.ref('base.group_allow_export').id)]
        exported = Item.search([]).export_data(['name', 'order_value'])['datas']
        self.assertEqual(exported, [[self.order_a.name, 60000.0]])
        with self.assertRaises(AccessError):
            self.item_b.with_user(self.director_a).export_data(['name', 'order_value'])
        orders = self.env['sale.order'].with_user(self.director_a).search([])
        self.assertNotIn(self.quote_b, orders, 'Sales rights of a director stay limited to own documents.')

    def test_user_without_a_forecasting_group(self):
        for model in ('linked.forecast.review', 'linked.forecast.item', 'linked.forecast.submission.line',
                      'linked.forecast.budget', 'linked.forecast.event', 'linked.forecast.expense'):
            with self.assertRaises(AccessError, msg=model):
                self.env[model].with_user(self.outsider).search([])

    def test_figures_without_accounting_rights(self):
        """ACC-05: a director sees the invoiced figures of own orders without accounting access."""
        self.assertFalse(self.director_a.has_group('account.group_account_invoice'))
        item = self.item_a.with_user(self.director_a)
        self.assertEqual((item.invoiced_cutoff, item.remaining), (30000.0, 30000.0))
        item.action_refresh()
        self.assertEqual(item.remaining, 30000.0)

    def test_calculated_fields_cannot_be_written(self):
        """NFR-03: figures behind a validation cannot be altered through the API."""
        item = self.item_a.with_user(self.director_a)
        for values in ({'remaining': 1.0}, {'done': True}, {'is_overbilled': False}, {'step': 5},
                       {'order_value': 1.0}, {'review_id': self.item_b.review_id.id},
                       {'order_completed': True}, {'source_stamp': 'x'}):
            with self.assertRaises(AccessError, msg=str(values)):
                item.write(values)
        with self.assertRaises(UserError):
            item.write({'order_response': 'close'})
        with self.assertRaises(AccessError):
            self.env['linked.forecast.item'].with_user(self.director_a).create(
                {'review_id': item.review_id.id, 'kind': 'order', 'order_id': self.order_a.id})
        with self.assertRaises(AccessError):
            item.unlink()
        with self.assertRaises(AccessError):
            item.review_id.write({'state': 'submitted'})
        with self.assertRaises(AccessError):
            self.cycle.with_user(self.director_a).write({'state': 'closed'})

    def test_md_cannot_alter_calculated_fields_either(self):
        with self.assertRaises(AccessError):
            self.item_a.with_user(self.md).write({'remaining': 1.0})

    def test_audit_trail_is_protected(self):
        """NFR-04: nobody changes or deletes an audit event through the app."""
        Event = self.env['linked.forecast.event']
        event = Event.search([('action', '=', 'cycle_opened'), ('cycle_id', '=', self.cycle.id)])
        self.assertEqual(len(event), 1)
        for record in (event.with_user(self.md), event.sudo()):
            with self.assertRaises(UserError):
                record.write({'note': 'Changed'})
            with self.assertRaises(UserError):
                record.unlink()
        with self.assertRaises(AccessError):
            Event.with_user(self.md).create({'company_id': self.company.id, 'user_id': self.md.id, 'action': 'x'})
        with self.assertRaises(AccessError):
            event.with_user(self.director_a).read(['action'])

    def test_md_acts_on_behalf(self):
        """ACC-04: the event names the acting user and the director concerned."""
        self.item_b.with_user(self.md).action_quote_include()
        self.assertTrue(self.quote_b.lf_include_in_budget)
        event = self.env['linked.forecast.event'].search(
            [('action', '=', 'quote_included'), ('res_id', '=', self.quote_b.id)])
        self.assertEqual((event.user_id, event.owner_id), (self.md, self.director_b))
        note = self.quote_b.message_ids.filtered(lambda m: 'included in the budget' in (m.body or ''))
        self.assertIn('on behalf of the director', note.body)

    def test_exception_list(self):
        """ACC-06: open quotes and orders without a salesperson in a forecasting group."""
        orphan = self.make_order([(self.product_fixed, 1, 100.0)], user=self.outsider)
        no_owner = self.make_order([(self.product_fixed, 1, 100.0)], confirm=False)
        no_owner.user_id = False
        completed = self.make_order([(self.product_fixed, 1, 100.0)], user=self.outsider)
        completed.x_lf_completed = True
        self.assertTrue(orphan.lf_exception)
        self.assertTrue(no_owner.lf_exception)
        self.assertFalse(completed.lf_exception)
        self.assertFalse(self.order_a.lf_exception)
        found = self.env['sale.order'].search([('lf_exception', '=', True), ('company_id', '=', self.company.id)])
        self.assertEqual(found, orphan | no_owner)

    def test_companies_are_separate(self):
        """ACC-03: records of a company the user does not belong to are not visible."""
        other = self.env['res.company'].create({'name': 'Other Forecast Company'})
        cycle = self.Cycle.sudo().create({
            'company_id': other.id, 'month': '2026-12-01', 'cutoff_date': '2026-11-30'})
        self.assertNotIn(cycle, self.Cycle.with_user(self.md).search([]))
        self.assertFalse(other._lf_is_md(self.md))
        with self.assertRaises(AccessError):
            other.with_user(self.md)._lf_check_md()
        with self.assertRaises(AccessError):
            self.env['linked.forecast.budget'].with_user(self.md)._lf_generate(
                other, self.d('2026-03-01'), self.d('2027-02-28'), cycle)

    def test_md_acts_on_another_directors_quote(self):
        """ACC-04: a Managing Director confirms a director's quote with their own sales rights."""
        self.env['linked.forecast.quote.action'].with_user(self.md).create(
            {'item_id': self.item_b.id, 'action': 'confirm', 'comment': 'Confirmed for the director'}).action_apply()
        self.assertEqual(self.quote_b.state, 'sale')
        event = self.env['linked.forecast.event'].search(
            [('action', '=', 'quote_confirmed'), ('res_id', '=', self.quote_b.id)])
        self.assertEqual((event.user_id, event.owner_id), (self.md, self.director_b))
        with self.assertRaises(AccessError):
            self.env['linked.forecast.quote.action'].with_user(self.director_a).create(
                {'item_id': self.item_b.id, 'action': 'cancel', 'comment': 'Not mine'}).action_apply()

    def test_md_sees_the_exception_list(self):
        orphan = self.make_order([(self.product_fixed, 1, 100.0)], user=self.outsider)
        found = self.env['sale.order'].with_user(self.md).search([('lf_exception', '=', True)])
        self.assertIn(orphan, found)
        self.assertFalse(self.env['sale.order'].with_user(self.director_a).search([('lf_exception', '=', True)]),
                         'A director sees only own sales documents.')

    def test_groups(self):
        md_group = self.env.ref('linked_forecast.group_forecast_md')
        director_group = self.env.ref('linked_forecast.group_forecast_director')
        self.assertIn(director_group, md_group.implied_ids)
        self.assertTrue(self.md.has_group('linked_forecast.group_forecast_director'))
        self.assertFalse(self.director_a.has_group('linked_forecast.group_forecast_md'))
