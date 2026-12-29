from datetime import date

from freezegun import freeze_time

from odoo import Command
from odoo.tests import tagged

from odoo.addons.linked_forecast.tests.common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestRecurring(ForecastCommon):
    """Recurring/SLA engagement type (BR-19, BR-06, FS-05)."""

    def recurring_order(self):
        self.product_fixed_arr.recurring_invoice = True
        order = self.make_order([(self.product_fixed_arr, 1, 1788.0, self.lob_arr)], confirm=False)
        if 'plan_id' in order._fields:
            # Odoo Subscriptions refuses a recurring item on an order without a recurring plan.
            Plan = self.env['sale.subscription.plan']
            order.plan_id = Plan.search([('billing_period_unit', '=', 'month'), ('billing_period_value', '=', 1)],
                                        limit=1) or Plan.create({
                                            'name': 'Monthly (test)', 'billing_period_value': 1,
                                            'billing_period_unit': 'month'})
            # Choosing a plan makes Odoo Subscriptions price the line again from the price list.
            order.order_line.price_unit = 1788.0
        order.action_confirm()
        self.assertEqual(order.amount_untaxed, 1788.0)
        return order

    def monthly_invoice(self, order, day):
        """One month of the subscription, invoiced and posted on ``day``."""
        line = order.order_line
        move = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': order.partner_invoice_id.id,
            'invoice_date': day, 'date': day,
            'invoice_line_ids': [Command.create({
                'product_id': line.product_id.id, 'quantity': 1.0, 'price_unit': line.price_unit,
                'tax_ids': [Command.clear()], 'sale_line_ids': [Command.link(line.id)],
            })],
        })
        move.action_post()
        return move

    def test_running_subscription_is_overbilled_as_written(self):
        """BR-04 is kept as written (system owner, 29 December 2026): no exemption for subscriptions.

        A subscription invoiced every month passes its ordered value in the second
        month. From then on the director keeps the order open, with a reason.
        """
        order = self.recurring_order()
        self.monthly_invoice(order, date(2026, 10, 15))
        self.monthly_invoice(order, date(2026, 11, 15))
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertTrue(item.is_overbilled)
        self.assertEqual(item.remaining, -1788.0)
        self.set_amounts(item, {DEC: 1788.0, JAN: 1788.0, FEB: 1788.0})
        item.with_user(self.director_a).write({'order_response': 'forecast', 'assumption': 'Monthly SLA fee'})
        self.assertFalse(item.done)
        self.assertIn('Overbilled', item.issues)
        item.with_user(self.director_a).write({
            'overbilled_response': 'keep_open', 'overbilled_reason': 'Subscription in progress'})
        self.assertTrue(item.done, item.issues)
        self.assertEqual(item.total_forecast, 5364.0)

    def test_recurring_item_may_exceed_remaining(self):
        order = self.recurring_order()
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
