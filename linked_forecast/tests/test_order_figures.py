from datetime import date

from freezegun import freeze_time

from odoo import Command
from odoo.tests import tagged

from ..services import order_figures
from .common import ForecastCommon

CUTOFF = date(2026, 11, 30)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestOrderFigures(ForecastCommon):
    """Order calculations (BR-01 to BR-04, ORD-02, ORD-03, ORD-06, BR-19)."""

    def figures(self, order):
        return order_figures.compute(self.env, order, CUTOFF)[order.id]

    def test_draft_invoice_is_pending_not_invoiced(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(order, '2026-11-20', post=False, quantities={self.product_fixed: 0.3})
        figures = self.figures(order)
        self.assertEqual(figures['order_value'], 100000.0)
        self.assertEqual(figures['draft_invoiced'], 30000.0)
        self.assertEqual(figures['invoiced_cutoff'], 0.0)
        self.assertEqual(figures['remaining'], 100000.0)

    def test_cutoff_and_current_month(self):
        """BR-03: remaining is measured at the cut-off; later invoices are 'this month'."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(order, '2026-11-20', quantities={self.product_fixed: 0.4})
        self.invoice(order, '2026-12-02', quantities={self.product_fixed: 0.1})
        figures = self.figures(order)
        self.assertEqual(figures['invoiced_cutoff'], 40000.0)
        self.assertEqual(figures['invoiced_current'], 10000.0)
        self.assertEqual(figures['remaining'], 60000.0)
        self.assertFalse(figures['is_overbilled'])

    def test_accounting_date_decides_the_month(self):
        """TD-04: an invoice dated in November but posted with a December accounting date is 'this month'."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        move = self.invoice(order, '2026-11-28', post=False, quantities={self.product_fixed: 0.2})
        move.date = date(2026, 12, 1)
        move.action_post()
        self.assertEqual(move.date, date(2026, 12, 1))
        figures = self.figures(order)
        self.assertEqual(figures['invoiced_cutoff'], 0.0)
        self.assertEqual(figures['invoiced_current'], 20000.0)

    def test_credit_note_reduces_invoiced(self):
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        move = self.invoice(order, '2026-10-15', quantities={self.product_fixed: 0.5})
        refund = move._reverse_moves([{'date': date(2026, 11, 10), 'invoice_date': date(2026, 11, 10)}])
        refund.invoice_line_ids.quantity = 0.2
        refund.action_post()
        figures = self.figures(order)
        self.assertEqual(figures['invoiced_cutoff'], 30000.0)
        self.assertEqual(figures['remaining'], 70000.0)

    def test_down_payment(self):
        """A down payment counts as invoiced; its order line adds nothing to the order value."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        wizard = self.env['sale.advance.payment.inv'].with_context(
            active_model='sale.order', active_ids=order.ids, active_id=order.id).create({
                'advance_payment_method': 'fixed', 'fixed_amount': 20000.0})
        wizard.create_invoices()
        move = order.invoice_ids
        move.write({'invoice_date': date(2026, 11, 5), 'date': date(2026, 11, 5)})
        move.action_post()
        figures = self.figures(order)
        self.assertEqual(figures['order_value'], 100000.0)
        self.assertEqual(figures['invoiced_cutoff'], 20000.0)
        self.assertEqual(figures['remaining'], 80000.0)
        self.assertFalse(figures['is_overbilled'])

    def test_line_level_overbilling(self):
        """BR-01: one line invoiced above its ordered quantity makes the order overbilled."""
        order = self.make_order([(self.product_manual, 10, 1000.0), (self.product_fixed, 1, 90000.0)])
        self.invoice(order, '2026-11-12', quantities={self.product_manual: 12})
        figures = self.figures(order)
        self.assertEqual(figures['invoiced_cutoff'], 12000.0)
        self.assertLess(figures['invoiced_cutoff'], figures['order_value'])
        self.assertTrue(figures['is_overbilled'])

    def test_order_level_overbilling(self):
        order = self.make_order([(self.product_manual, 10, 1000.0)])
        self.invoice(order, '2026-11-12', quantities={self.product_manual: 10})
        self.assertFalse(self.figures(order)['is_overbilled'])
        self.invoice(order, '2026-11-25', quantities={self.product_manual: 1})
        figures = self.figures(order)
        self.assertTrue(figures['is_overbilled'])
        self.assertEqual(figures['remaining'], -1000.0)

    def test_overbilling_after_cutoff_does_not_count(self):
        order = self.make_order([(self.product_manual, 10, 1000.0)])
        self.invoice(order, '2026-12-02', quantities={self.product_manual: 11})
        self.assertFalse(self.figures(order)['is_overbilled'])

    def test_delivered_not_invoiced(self):
        """BR-02: delivered quantity without a posted invoice, at the order price."""
        order = self.make_order([(self.product_manual, 10, 1000.0)])
        order.order_line.qty_delivered = 4
        figures = self.figures(order)
        self.assertTrue(figures['has_uninvoiced'])
        self.assertEqual(figures['uninvoiced'], 4000.0)
        self.invoice(order, '2026-12-02', post=False)
        figures = self.figures(order)
        self.assertEqual(figures['uninvoiced'], 4000.0, 'A draft invoice does not clear the amount.')
        self.assertEqual(figures['draft_invoiced'], 4000.0)
        order.invoice_ids.action_post()
        self.assertFalse(self.figures(order)['has_uninvoiced'])

    def test_engagement_types(self):
        """BR-19 and TD-01: the type follows the invoicing policy of the item."""
        order = self.make_order([
            (self.product_tm, 1, 100.0), (self.product_manual, 1, 100.0),
            (self.product_milestone, 1, 100.0), (self.product_fixed, 1, 100.0)], confirm=False)
        types = [line._lf_engagement_type() for line in order.order_line]
        self.assertEqual(types, ['tm', 'tm', 'milestone', 'fixed'])
        goods = self.env['product.product'].create({'name': 'Goods', 'type': 'consu', 'list_price': 10.0})
        order.write({'order_line': [Command.create({'product_id': goods.id, 'product_uom_qty': 1})]})
        self.assertEqual(order.order_line[-1]._lf_engagement_type(), 'fixed')
        self.assertTrue(self.figures(order)['allows_excess'])

    def test_groups_for_split(self):
        """Lines are grouped by income account and LOB; a line without a LOB is flagged."""
        order = self.make_order([
            (self.product_fixed, 1, 100000.0, self.lob_ps),
            (self.product_fixed_arr, 1, 50000.0, self.lob_arr),
            (self.product_fixed_arr, 1, 5000.0, None)])
        figures = self.figures(order)
        self.assertTrue(figures['missing_lob'])
        groups = {g['key']: g for g in order_figures.groups_for_split(figures)}
        self.assertEqual(set(groups), {
            (self.income_ps.id, self.lob_ps.id, False),
            (self.income_arr.id, self.lob_arr.id, False),
            (self.income_arr.id, False, False)})
        self.assertEqual(groups[(self.income_ps.id, self.lob_ps.id, False)]['remaining'], 100000.0)
