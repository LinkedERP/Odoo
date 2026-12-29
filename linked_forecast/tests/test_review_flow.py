from datetime import date

from freezegun import freeze_time

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestReviewFlow(ForecastCommon):
    """Quotes, orders, entries, forecasts and submission (QUO, ORD, FCT, CYC-05 to CYC-09)."""

    def quote_wizard(self, item, action, user=None, **values):
        user = user or item.owner_id
        return self.env['linked.forecast.quote.action'].with_user(user).create(
            dict(values, item_id=item.id, action=action))

    def close_wizard(self, item, user=None, **values):
        user = user or item.owner_id
        values.setdefault('reason_id', self.reason_close.id)
        return self.env['linked.forecast.close.order'].with_user(user).create(dict(values, item_id=item.id))

    def as_owner(self, item):
        return item.with_user(item.owner_id)

    def forecast(self, item, amounts, assumption='Per project plan', reason=None):
        self.set_amounts(item, amounts)
        values = {'order_response': 'forecast', 'assumption': assumption}
        if reason:
            values['reason_id'] = reason.id
        self.as_owner(item).write(values)

    # ------------------------------------------------------------------
    # Quotes
    # ------------------------------------------------------------------
    def test_quote_required_when_expiring(self):
        """QUO-02 and QUO-03: a response is required for a quote expired or expiring within 7 days."""
        soon = self.make_order([(self.product_fixed, 1, 1000.0)], confirm=False, validity='2026-12-10')
        later = self.make_order([(self.product_fixed, 1, 1000.0)], confirm=False, validity='2026-12-11')
        expired = self.make_order([(self.product_fixed, 1, 1000.0)], confirm=False, validity='2026-11-15')
        undated = self.make_order([(self.product_fixed, 1, 1000.0)], confirm=False)
        cycle = self.run_cycle()
        required = {order: self.item_of(cycle, self.director_a, order).is_required
                    for order in (soon, later, expired, undated)}
        self.assertEqual(required, {soon: True, later: False, expired: True, undated: True})
        item_later = self.item_of(cycle, self.director_a, later)
        self.assertTrue(item_later.done, 'A quote that needs no response does not block the review.')
        self.as_owner(item_later).action_quote_no_action()
        self.assertEqual(item_later.quote_response, 'no_action')
        with self.assertRaises(UserError):
            self.as_owner(self.item_of(cycle, self.director_a, soon)).action_quote_no_action()
        with self.assertRaises(UserError):
            self.as_owner(self.item_of(cycle, self.director_a, soon)).write({'quote_response': 'confirm'})

    def test_quote_confirm_moves_to_order_step(self):
        """QUO-04 and QUO-05: confirmation in Odoo; the order then needs a forecast in the same review."""
        quote = self.make_order([(self.product_fixed, 1, 30000.0)], confirm=False, validity='2026-12-05')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, quote)
        self.assertEqual((item.kind, item.step), ('quote', 1))
        mails_before = self.env['mail.mail'].sudo().search_count([('model', '=', 'sale.order')])
        self.quote_wizard(item, 'confirm', comment='Signed by the customer').action_apply()
        self.assertEqual(quote.state, 'sale')
        self.assertEqual((item.kind, item.step, item.quote_response), ('order', 4, 'confirm'))
        self.assertFalse(item.done, 'The new order needs a forecast.')
        self.assertEqual(sorted(item.amount_ids.mapped('month')), [DEC, JAN, FEB])
        self.assertEqual(
            self.env['mail.mail'].sudo().search_count([('model', '=', 'sale.order')]), mails_before,
            'TD-06: no confirmation email to the customer.')
        event = self.env['linked.forecast.event'].search(
            [('action', '=', 'quote_confirmed'), ('res_id', '=', quote.id)])
        self.assertEqual(event.user_id, self.director_a)
        note = quote.message_ids.filtered(lambda m: 'confirmed from the forecast review' in (m.body or ''))
        self.assertTrue(note)
        self.assertTrue(note.subtype_id.internal, 'ODO-03: the note is internal.')

    def test_quote_cancel_and_extend_rules(self):
        quote = self.make_order([(self.product_fixed, 1, 30000.0)], confirm=False, validity='2026-12-05')
        other = self.make_order([(self.product_fixed, 1, 5000.0)], confirm=False, validity='2026-12-04')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, quote)
        with self.assertRaises(UserError):
            self.quote_wizard(item, 'extend', comment='Customer asked', new_date='2026-12-03').action_apply()
        with self.assertRaises(UserError):
            self.quote_wizard(item, 'extend', new_date='2027-01-31').action_apply()
        self.quote_wizard(item, 'extend', comment='Customer board meets in January',
                          new_date='2027-01-31').action_apply()
        self.assertEqual(quote.validity_date, date(2027, 1, 31))
        self.assertEqual(item.quote_response, 'extend')
        self.assertTrue(item.done)
        self.assertEqual(item.extension_count, 1, 'QUO-08: extensions are counted.')
        self.assertIn('Customer board meets in January', item.extension_history)

        item_other = self.item_of(cycle, self.director_a, other)
        with self.assertRaises(UserError):
            self.quote_wizard(item_other, 'cancel').action_apply()
        self.quote_wizard(item_other, 'cancel', comment='Lost to a competitor').action_apply()
        self.assertEqual(other.state, 'cancel')
        self.assertEqual(item_other.quote_response, 'cancel')
        self.assertTrue(item_other.done)

    def test_stale_record_stops_the_update(self):
        """ODO-06: no update when the Odoo record changed since it was displayed."""
        quote = self.make_order([(self.product_fixed, 1, 30000.0)], confirm=False, validity='2026-12-05')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, quote)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE sale_order SET write_date = write_date + interval '5 seconds' WHERE id = %s", [quote.id])
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            self.quote_wizard(item, 'confirm').action_apply()
        self.assertEqual(quote.state, 'draft')
        self.as_owner(item).action_refresh()
        self.quote_wizard(item, 'confirm').action_apply()
        self.assertEqual(quote.state, 'sale')

    def test_quote_included_in_budget(self):
        """QUO-09: a quote is left out unless included; then it needs months, a total and an assumption."""
        quote = self.make_order([(self.product_fixed, 1, 30000.0)], confirm=False, validity='2027-03-31')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, quote)
        self.assertFalse(item.amount_ids)
        self.as_owner(item).action_quote_include()
        self.assertTrue(quote.lf_include_in_budget)
        self.assertFalse(item.done)
        self.set_amounts(item, {JAN: 30000.0})
        self.as_owner(item).write({'assumption': 'Decision expected in January'})
        self.assertTrue(item.done, item.issues)
        submission = self.submit(cycle, self.director_a)
        self.assertEqual(submission.line_ids.mapped('source_type'), ['quote'])
        self.assertEqual(submission.line_ids.amount, 30000.0)
        review = self.review_of(cycle, self.director_a)
        review.with_user(self.md)._lf_reopen('Quote withdrawn')
        self.as_owner(item).action_quote_exclude()
        self.assertFalse(item.amount_ids)
        self.assertFalse(self.submit(cycle, self.director_a).line_ids)

    def test_sequence_quotes_before_orders(self):
        """CYC-05: order steps cannot start while a required quote response is outstanding."""
        self.make_order([(self.product_fixed, 1, 30000.0)], confirm=False, validity='2026-12-05')
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        with self.assertRaises(UserError):
            self.as_owner(item).write({'order_response': 'forecast'})

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def submit(self, cycle, user, acting=None):
        review = self.review_of(cycle, user)
        review.with_user(acting or user).action_submit()
        return review.submission_ids.filtered(lambda s: s.state == 'current')

    def test_order_steps(self):
        overbilled = self.make_order([(self.product_manual, 10, 1000.0)])
        self.invoice(overbilled, '2026-11-12', quantities={self.product_manual: 11})
        delivered = self.make_order([(self.product_manual, 10, 1000.0)])
        delivered.order_line.qty_delivered = 4
        partly = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(partly, '2026-11-20', quantities={self.product_fixed: 0.4})
        full = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(full, '2026-11-20')
        cycle = self.run_cycle()
        steps = {order: self.item_of(cycle, self.director_a, order).step
                 for order in (overbilled, delivered, partly, full)}
        self.assertEqual(steps, {overbilled: 2, delivered: 3, partly: 4, full: 5})
        review = self.review_of(cycle, self.director_a)
        self.assertEqual((review.step2_total, review.step3_total, review.step4_total, review.step5_total),
                         (1, 1, 1, 1))
        self.assertEqual(review.open_count, 4)

    def test_forecast_below_remaining_needs_reason(self):
        """BR-05, FS-style check: a fixed-price forecast below the remaining value needs a reason."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(order, '2026-11-20', quantities={self.product_fixed: 0.4})
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.remaining, 60000.0)
        self.forecast(item, {DEC: 20000.0, JAN: 20000.0, FEB: 10000.0})
        self.assertFalse(item.done)
        self.assertIn('BR-05', item.issues)
        self.as_owner(item).write({'reason_id': self.reason_short.id})
        self.assertTrue(item.done, item.issues)

    def test_forecast_above_remaining(self):
        """BR-06: above the remaining value only for time and material or recurring items."""
        fixed = self.make_order([(self.product_fixed, 1, 60000.0)])
        tm = self.make_order([(self.product_manual, 60, 1000.0)])
        cycle = self.run_cycle()
        item_fixed = self.item_of(cycle, self.director_a, fixed)
        item_tm = self.item_of(cycle, self.director_a, tm)
        self.forecast(item_fixed, {DEC: 30000.0, JAN: 30000.0, FEB: 5000.0})
        self.assertFalse(item_fixed.done)
        self.assertIn('BR-06', item_fixed.issues)
        self.forecast(item_tm, {DEC: 30000.0, JAN: 30000.0, FEB: 5000.0})
        self.assertTrue(item_tm.done, item_tm.issues)
        self.set_amounts(item_fixed, {FEB: 0.0})
        self.assertTrue(item_fixed.done, item_fixed.issues)

    def test_forecast_needs_assumption_and_months(self):
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.forecast(item, {DEC: 60000.0}, assumption=False)
        self.assertIn('assumption', item.issues)
        self.as_owner(item).write({'assumption': 'Invoice on signature'})
        self.assertTrue(item.done, item.issues)
        with self.assertRaises(UserError):
            self.env['linked.forecast.amount'].with_user(self.director_a).create(
                {'item_id': item.id, 'month': '2026-11-01', 'amount': 1.0})

    def test_current_month_invoice_must_be_covered(self):
        """BR-03: the amount already invoiced this month is offered in the current month."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(order, '2026-12-02', quantities={self.product_fixed: 0.25})
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.invoiced_current, 25000.0)
        self.assertEqual(item.remaining, 100000.0)
        self.assertEqual(item.amount_ids.filtered(lambda a: a.month == DEC).amount, 25000.0)

    def test_nil_forecast(self):
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.as_owner(item).write({'order_response': 'nil'})
        self.assertFalse(item.done)
        self.as_owner(item).write({'reason_id': self.reason_nil.id, 'assumption': 'Project on hold until March'})
        self.assertTrue(item.done, item.issues)
        submission = self.submit(cycle, self.director_a)
        self.assertEqual(len(submission.line_ids), 1)
        self.assertTrue(submission.line_ids.is_nil)
        self.assertEqual(submission.line_ids.amount, 0.0)

    def test_overbilled_keep_open(self):
        """ORD-04: an overbilled order is closed, or kept open with a reason; it may then exceed its value."""
        order = self.make_order([(self.product_fixed, 1, 10000.0), (self.product_fixed_arr, 1, 10000.0, self.lob_arr)])
        self.invoice(order, '2026-11-12', quantities={self.product_fixed: 1.5})
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.step, 2)
        self.assertTrue(item.is_overbilled)
        self.as_owner(item).write({'overbilled_response': 'keep_open'})
        self.assertIn('reason is required', item.issues)
        self.as_owner(item).write({'overbilled_reason': 'Change request to be added to the order'})
        self.forecast(item, {DEC: 8000.0, JAN: 0.0, FEB: 0.0})
        self.assertTrue(item.done, item.issues)

    def test_delivered_not_invoiced_responses(self):
        """ORD-06 and ORD-07: raise the invoice, or record a reason and the expected month."""
        order = self.make_order([(self.product_manual, 10, 1000.0)])
        order.order_line.qty_delivered = 4
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual((item.step, item.uninvoiced), (3, 4000.0))
        self.forecast(item, {DEC: 4000.0, JAN: 3000.0, FEB: 3000.0})
        self.assertFalse(item.done)
        self.as_owner(item).write({'delivery_response': 'invoiced'})
        self.assertIn('No draft invoice', item.issues)
        self.as_owner(item).write({'delivery_response': 'defer', 'delivery_reason': 'Awaiting purchase order'})
        self.assertIn('expected month', item.issues)
        self.as_owner(item).write({'expected_month': '2027-01-01'})
        self.assertTrue(item.done, item.issues)
        action = self.as_owner(item).action_raise_invoice()
        self.assertEqual(action['context']['active_ids'], order.ids)
        self.invoice(order, '2026-12-03', post=False)
        self.as_owner(item).action_refresh()
        self.as_owner(item).write({'delivery_response': 'invoiced'})
        self.assertTrue(item.done, item.issues)

    def test_close_order(self):
        """ORD-05 and BR-10: closing sets Completed in Odoo; later forecast amounts are removed first."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        self.invoice(order, '2026-11-20')
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.step, 5)
        self.set_amounts(item, {JAN: 500.0})
        with self.assertRaises(UserError):
            self.close_wizard(item).action_apply()
        with self.assertRaises(UserError):
            self.close_wizard(item, remove_later=True, replacement_order_id=order.id).action_apply()
        self.assertFalse(order.x_lf_completed)
        self.close_wizard(item, remove_later=True, comment='Delivered in full').action_apply()
        self.assertTrue(order.x_lf_completed)
        self.assertEqual(item.order_response, 'close')
        self.assertTrue(item.done, item.issues)
        self.assertFalse(item.amount_ids.filtered(lambda a: a.month > DEC))
        event = self.env['linked.forecast.event'].search(
            [('action', '=', 'order_closed'), ('res_id', '=', order.id)])
        self.assertEqual(len(event), 1)
        self.assertIn('Delivered in full', event.note)
        self.assertTrue(order.message_ids.filtered(lambda m: 'Order closed' in (m.body or '')))

    def test_completed_order_with_current_month_invoice(self):
        """ORD-14: a Completed order stays in the review only while it carries a current-month invoice."""
        gone = self.make_order([(self.product_fixed, 1, 5000.0)])
        self.invoice(gone, '2026-11-20')
        gone.x_lf_completed = True
        stays = self.make_order([(self.product_fixed, 1, 8000.0)])
        self.invoice(stays, '2026-12-02')
        stays.x_lf_completed = True
        cycle = self.run_cycle()
        self.assertFalse(self.item_of(cycle, self.director_a, gone))
        item = self.item_of(cycle, self.director_a, stays)
        self.assertTrue(item.order_completed)
        self.assertEqual(item.amount_ids.mapped('month'), [DEC])
        self.assertEqual(item.amount_ids.amount, 8000.0)
        self.assertIn('assumption', item.issues)
        self.as_owner(item).write({'assumption': 'Final invoice raised on 2 December'})
        self.assertTrue(item.done, item.issues)
        submission = self.submit(cycle, self.director_a)
        self.assertEqual(submission.line_ids.amount, 8000.0)

    def test_milestones(self):
        """FCT-12 and FCT-13: open milestones are proposed in their month; a new date updates Odoo."""
        order = self.make_order([(self.product_milestone, 1, 80000.0)])
        line = order.order_line
        project = self.env['project.project'].create({'name': 'Milestone project', 'allow_milestones': True})
        Milestone = self.env['project.milestone']
        first = Milestone.create({'name': 'Design', 'project_id': project.id, 'sale_line_id': line.id,
                                  'quantity_percentage': 0.25, 'deadline': '2026-12-18'})
        second = Milestone.create({'name': 'Go-live', 'project_id': project.id, 'sale_line_id': line.id,
                                   'quantity_percentage': 0.75, 'deadline': '2027-02-10'})
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        rows = {a.milestone_id: a for a in item.amount_ids if a.milestone_id}
        self.assertEqual((rows[first].month, rows[first].amount), (DEC, 20000.0))
        self.assertEqual((rows[second].month, rows[second].amount), (FEB, 60000.0))
        rows[second].with_user(self.director_a).write({'milestone_date': '2027-01-20'})
        self.assertEqual(second.deadline, date(2027, 1, 20))
        self.assertEqual(rows[second].month, JAN)
        event = self.env['linked.forecast.event'].search([('action', '=', 'milestone_date')])
        self.assertEqual((event.old_value, event.new_value), ('2027-02-10', '2027-01-20'))
        self.as_owner(item).write({'order_response': 'forecast', 'assumption': 'Per milestone plan'})
        self.assertTrue(item.done, item.issues)

    def test_entry_aids(self):
        """FCT-07: bill in full, equal instalments, repeat an amount, quantity x rate."""
        order = self.make_order([(self.product_fixed, 1, 100000.0)])
        cycle = self.run_cycle()
        item = self.as_owner(self.item_of(cycle, self.director_a, order))

        def amounts():
            return {a.month: a.amount for a in item.amount_ids}

        item.write({'aid_start': JAN})
        item.action_aid_full()
        self.assertEqual(amounts(), {DEC: 0.0, JAN: 100000.0, FEB: 0.0})
        item.write({'aid_start': DEC, 'aid_months': 3})
        item.action_aid_instalments()
        self.assertEqual(amounts(), {DEC: 33333.33, JAN: 33333.33, FEB: 33333.34})
        item.write({'aid_start': JAN, 'aid_months': 0, 'aid_amount': 1500.0})
        item.action_aid_repeat()
        self.assertEqual(amounts(), {DEC: 33333.33, JAN: 1500.0, FEB: 1500.0})
        item.write({'aid_start': DEC, 'aid_months': 2, 'aid_quantity': 40, 'aid_rate': 950.0})
        item.action_aid_quantity_rate()
        self.assertEqual(amounts(), {DEC: 38000.0, JAN: 38000.0, FEB: 1500.0})

    # ------------------------------------------------------------------
    # Entries without a sales order
    # ------------------------------------------------------------------
    def make_entry(self, user=None, name='Expected renewal'):
        user = user or self.director_a
        return self.env['linked.forecast.entry'].with_user(user).create({
            'name': name, 'partner_id': self.customer.id, 'account_id': self.income_arr.id,
            'lob_id': self.lob_arr.id, 'company_id': self.company.id, 'owner_id': user.id,
        })

    def test_entry_confirm_and_persist(self):
        """FCT-10 and FCT-11: an entry is forecast, persists across cycles and asks for a response each cycle."""
        self.make_order([(self.product_fixed, 1, 1000.0)], user=self.director_b)
        cycle = self.run_cycle()
        entry = self.make_entry()
        item = self.item_of(cycle, self.director_a, entry)
        self.assertEqual((item.kind, item.step), ('entry', 6))
        self.assertFalse(item.done)
        self.set_amounts(item, {DEC: 0.0, JAN: 12000.0, FEB: 12000.0})
        self.as_owner(item).write({'entry_response': 'confirm', 'assumption': 'Renewal agreed verbally'})
        self.assertTrue(item.done, item.issues)
        submission = self.submit(cycle, self.director_a)
        self.assertEqual(sorted(submission.line_ids.mapped('month')), [JAN, FEB])
        self.assertEqual(submission.line_ids.mapped('lob_id'), self.lob_arr)
        with freeze_time('2027-01-04 08:00:00'):
            january = self.run_cycle()
            next_item = self.item_of(january, self.director_a, entry)
            self.assertTrue(next_item)
            self.assertFalse(next_item.entry_response, 'A response is asked again in the next cycle.')
            self.assertEqual({a.month: a.amount for a in next_item.amount_ids}, {JAN: 12000.0, FEB: 12000.0})
            self.assertEqual(next_item.assumption, 'Renewal agreed verbally')
            self.assertEqual(next_item.previous_item_id, item)

    def test_entry_link_to_quote(self):
        """FCT-11: linking moves the forecast to the quote, which is then included in the budget."""
        quote = self.make_order([(self.product_fixed_arr, 1, 24000.0, self.lob_arr)],
                                confirm=False, validity='2027-03-31')
        cycle = self.run_cycle()
        entry = self.make_entry()
        item = self.item_of(cycle, self.director_a, entry)
        self.set_amounts(item, {JAN: 12000.0, FEB: 12000.0})
        self.as_owner(item).write({'assumption': 'Renewal', 'link_order_id': quote.id})
        self.as_owner(item).action_entry_link()
        self.assertEqual((entry.state, entry.linked_order_id), ('linked', quote))
        self.assertTrue(item.done)
        target = self.item_of(cycle, self.director_a, quote)
        self.assertTrue(quote.lf_include_in_budget)
        self.assertEqual({a.month: a.amount for a in target.amount_ids if a.amount}, {JAN: 12000.0, FEB: 12000.0})
        self.assertEqual(target.assumption, 'Renewal')
        self.assertTrue(target.done, target.issues)
        submission = self.submit(cycle, self.director_a)
        self.assertEqual(set(submission.line_ids.mapped('source_type')), {'quote'})
        self.assertEqual(sum(submission.line_ids.mapped('amount')), 24000.0)

    def test_entry_withdraw_and_no_delete(self):
        self.make_order([(self.product_fixed, 1, 1000.0)], user=self.director_b)
        cycle = self.run_cycle()
        entry = self.make_entry()
        item = self.item_of(cycle, self.director_a, entry)
        with self.assertRaises(UserError):
            entry.with_user(self.director_a).unlink()
        with self.assertRaises(UserError):
            entry.with_user(self.director_a).write({'state': 'billed'})
        self.as_owner(item).action_entry_withdraw()
        self.assertEqual(entry.state, 'withdrawn')
        self.assertTrue(item.done)
        self.assertFalse(self.submit(cycle, self.director_a).line_ids)

    # ------------------------------------------------------------------
    # Submission
    # ------------------------------------------------------------------
    def test_submission_blocked_by_outstanding_items(self):
        self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        with self.assertRaises(UserError) as error:
            self.submit(cycle, self.director_a)
        self.assertIn('Outstanding items', str(error.exception))
        self.assertEqual(self.review_of(cycle, self.director_a).state, 'draft')

    def test_submission_split_by_account_and_lob(self):
        """BR-09: remaining 60 000 PS and 40 000 ARR; 50 000 is split 30 000 and 20 000."""
        order = self.make_order([
            (self.product_fixed, 1, 100000.0, self.lob_ps),
            (self.product_fixed_arr, 1, 50000.0, self.lob_arr)])
        self.invoice(order, '2026-11-20', quantities={self.product_fixed: 0.4, self.product_fixed_arr: 0.2})
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.assertEqual(item.remaining, 100000.0)
        self.forecast(item, {DEC: 50000.0, JAN: 0.0, FEB: 0.0}, reason=self.reason_short)
        submission = self.submit(cycle, self.director_a)
        split = {(line.account_id, line.lob_id): line.amount for line in submission.line_ids}
        self.assertEqual(split, {
            (self.income_ps, self.lob_ps): 30000.0,
            (self.income_arr, self.lob_arr): 20000.0})
        self.assertEqual(set(submission.line_ids.mapped('month')), {DEC})
        self.assertEqual(submission.total_income, 50000.0)
        self.assertEqual(set(submission.line_ids.mapped('rate')), {1.0})
        note = order.message_ids.filtered(lambda m: 'Forecast submitted, version 1' in (m.body or ''))
        self.assertTrue(note, 'ODO-03: a readable note on the order.')
        self.assertIn('Per project plan', note.body)

    def test_submission_versions_and_reopen(self):
        """CYC-08 and CYC-09: read-only once submitted; reopening by an MD keeps the last version current."""
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.forecast(item, {DEC: 60000.0, JAN: 0.0, FEB: 0.0})
        first = self.submit(cycle, self.director_a)
        review = self.review_of(cycle, self.director_a)
        self.assertEqual((review.state, review.version, first.version), ('submitted', 1, 1))
        self.assertFalse(first.is_late)
        with self.assertRaises(UserError):
            self.as_owner(item).write({'assumption': 'Changed after submission'})
        with self.assertRaises(UserError):
            self.set_amounts(item, {JAN: 1.0})
        with self.assertRaises(UserError):
            review.with_user(self.director_a).action_submit()
        with self.assertRaises(AccessError):
            review.with_user(self.director_a)._lf_reopen('I want to change it')
        with self.assertRaises(UserError):
            review.with_user(self.md)._lf_reopen('  ')
        self.env['linked.forecast.reopen'].with_user(self.md).create(
            {'review_id': review.id, 'reason': 'Customer moved the invoice'}).action_apply()
        self.assertEqual(review.state, 'reopened')
        self.assertEqual(first.state, 'current', 'The last submission stays current until the next one.')
        self.set_amounts(item, {DEC: 0.0, JAN: 60000.0})
        second = self.submit(cycle, self.director_a)
        self.assertEqual((second.version, second.state, first.state), (2, 'current', 'superseded'))
        self.assertEqual(second.line_ids.month, JAN)
        self.assertEqual(first.line_ids.month, DEC, 'The earlier version is kept unchanged.')
        with self.assertRaises(UserError):
            first.sudo().line_ids.write({'amount': 1.0})
        with self.assertRaises(UserError):
            first.sudo().unlink()

    def test_late_submission_is_flagged(self):
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.forecast(item, {DEC: 60000.0, JAN: 0.0, FEB: 0.0})
        with freeze_time('2026-12-11 08:00:00'):
            submission = self.submit(cycle, self.director_a)
        self.assertTrue(submission.is_late)
        self.assertTrue(self.review_of(cycle, self.director_a).is_late)

    def test_md_submits_on_behalf(self):
        """ACC-04: a Managing Director acts for a director; the audit trail names both."""
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.set_amounts(item, {DEC: 60000.0}, user=self.md)
        item.with_user(self.md).write({'order_response': 'forecast', 'assumption': 'Entered for the director'})
        submission = self.submit(cycle, self.director_a, acting=self.md)
        self.assertEqual(submission.submitted_by, self.md)
        self.assertEqual(submission.user_id, self.director_a)
        event = self.env['linked.forecast.event'].search(
            [('action', '=', 'review_submitted'), ('res_id', '=', submission.review_id.id)])
        self.assertEqual((event.user_id, event.owner_id), (self.md, self.director_a))
        note = order.message_ids.filtered(lambda m: 'Forecast submitted' in (m.body or ''))
        self.assertIn('on behalf of the director', note.body)

    def test_refresh_at_submission_catches_new_invoice(self):
        """ODO-01: figures are refreshed at submission; a forecast made invalid stops the submission."""
        order = self.make_order([(self.product_fixed, 1, 60000.0)])
        cycle = self.run_cycle()
        item = self.item_of(cycle, self.director_a, order)
        self.forecast(item, {DEC: 60000.0, JAN: 0.0, FEB: 0.0})
        self.assertTrue(item.done)
        self.invoice(order, '2026-11-28', quantities={self.product_fixed: 0.5})
        with self.assertRaises(UserError):
            self.submit(cycle, self.director_a)
        self.assertEqual(self.review_of(cycle, self.director_a).state, 'draft')
        self.as_owner(item).action_refresh()
        self.assertEqual(item.remaining, 30000.0)
        self.assertIn('BR-06', item.issues)
