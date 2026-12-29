from datetime import date

from freezegun import freeze_time

from odoo.tests import tagged

from odoo.addons.linked_forecast.tests.common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestRecurring(ForecastCommon):
    """Recurring/SLA engagement type (BR-19, BR-06, FS-05)."""

    def test_recurring_item_may_exceed_remaining(self):
        self.product_fixed_arr.recurring_invoice = True
        order = self.make_order([(self.product_fixed_arr, 1, 1788.0, self.lob_arr)], confirm=False)
        if 'plan_id' in order._fields:
            # Odoo Subscriptions refuses a recurring item on an order without a recurring plan.
            Plan = self.env['sale.subscription.plan']
            order.plan_id = Plan.search([('billing_period_unit', '=', 'month'), ('billing_period_value', '=', 1)],
                                        limit=1) or Plan.create({
                                            'name': 'Monthly (test)', 'billing_period_value': 1,
                                            'billing_period_unit': 'month'})
        order.action_confirm()
        self.assertEqual(order.order_line._lf_engagement_type(), 'recurring')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.engagement_types, 'Recurring/SLA')
        self.assertTrue(item.allows_excess)
        self.set_amounts(item, {DEC: 1788.0, JAN: 1788.0, FEB: 1788.0})
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Monthly SLA fee'})
        self.assertTrue(item.done, item.issues)
        self.assertEqual(item.total_forecast, 5364.0)

    def test_other_items_are_unchanged(self):
        order = self.make_order([(self.product_fixed, 1, 100.0), (self.product_manual, 1, 100.0)], confirm=False)
        self.assertEqual([line._lf_engagement_type() for line in order.order_line], ['fixed', 'tm'])
