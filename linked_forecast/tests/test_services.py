from datetime import date

from odoo.tests import BaseCase, tagged

from ..services import allocation, patterns
from ..services.dates import add_months, month_range, months_between


@tagged('post_install', '-at_install')
class TestServices(BaseCase):
    """Pure calculations: patterns (7.2, 7.3) and the split by account and LOB (6.6)."""

    def test_average_bank_charges_example(self):
        """Technical Design 7.2: the average of three months, and with the once-off part excluded."""
        actuals = [(3000.00, False, 0.0), (2400.00, False, 0.0), (87600.00, False, 0.0)]
        self.assertAlmostEqual(patterns.average(actuals), 31000.00, places=2)
        actuals[2] = (87600.00, False, 81000.00)
        self.assertAlmostEqual(patterns.average(actuals), 4000.00, places=2)

    def test_average_br11(self):
        """BR-11: 3 000, nil and 6 000 give 3 000; with the third month excluded 1 500."""
        self.assertAlmostEqual(patterns.average([(3000, False, 0), (0, False, 0), (6000, False, 0)]), 3000)
        self.assertAlmostEqual(patterns.average([(3000, False, 0), (0, False, 0), (6000, True, 0)]), 1500)
        self.assertIsNone(patterns.average([(1, True, 0), (2, True, 0), (3, True, 0)]))

    def test_patterns(self):
        dec, jan, feb = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)
        amount = patterns.pattern_amount
        self.assertEqual(amount('average', dec, average_amount=120.5), 120.5)
        self.assertEqual(amount('fixed', jan, amount=25100), 25100)
        self.assertEqual(amount('qty_rate', jan, quantity=12, rate=41.50), 12 * 41.50)
        self.assertEqual(amount('nil', jan, amount=99), 0.0)
        # ES-03: users added each month at a rate per user.
        growing = [amount('growing', m, quantity=18, quantity_step=2, rate=30, start_month=dec)
                   for m in (dec, jan, feb)]
        self.assertEqual(growing, [540, 600, 660])
        # ES-02: quarterly in August, November, February.
        aug = date(2026, 8, 1)
        hits = [m for m in month_range(aug, date(2027, 2, 1))
                if amount('periodic', m, amount=8400, start_month=aug, interval_months=3)]
        self.assertEqual(hits, [aug, date(2026, 11, 1), feb])
        # ES-04: annual, January; EXP-20: once in the same month of the next year.
        annual = [m for m in month_range(jan, date(2028, 2, 1))
                  if amount('periodic', m, amount=5000, start_month=jan, interval_months=12)]
        self.assertEqual(annual, [jan, date(2028, 1, 1)])
        self.assertEqual(amount('once', jan, amount=60000, start_month=jan), 60000)
        self.assertEqual(amount('once', feb, amount=60000, start_month=jan), 0.0)
        self.assertEqual(amount('periodic', dec, amount=5000, start_month=jan, interval_months=12), 0.0)

    def test_propose_pattern(self):
        months = month_range(date(2026, 8, 1), date(2027, 2, 1))
        fixed = patterns.propose_pattern(dict.fromkeys(months, 11000.0))
        self.assertEqual(fixed, {'pattern': 'fixed', 'amount': 11000.0})
        quarterly = patterns.propose_pattern({m: (8400.0 if months_between(months[0], m) % 3 == 0 else 0.0) for m in months})
        self.assertEqual(quarterly['pattern'], 'periodic')
        self.assertEqual(quarterly['interval_months'], 3)
        once = patterns.propose_pattern({m: (60000.0 if m == months[1] else 0.0) for m in months})
        self.assertEqual((once['pattern'], once['start_month']), ('once', months[1]))
        self.assertEqual(patterns.propose_pattern(dict.fromkeys(months, 0.0)), {'pattern': 'nil'})
        override = patterns.propose_pattern({m: (15000.0 if m.month == 12 else 1500.0) for m in months})
        self.assertEqual(override['pattern'], 'fixed')
        self.assertEqual(override['overrides'], {date(2026, 12, 1): 15000.0})

    def test_split_br09_example(self):
        """BR-09: remaining 60 000 PS and 40 000 ARR; a forecast of 50 000 splits 30 000 and 20 000."""
        groups = [
            {'key': 'PS', 'remaining': 60000, 'order_value': 100000, 'allows_excess': False},
            {'key': 'ARR', 'remaining': 40000, 'order_value': 50000, 'allows_excess': False},
        ]
        dec = date(2026, 12, 1)
        self.assertEqual(allocation.allocate(groups, {dec: 50000}), {(dec, 'PS'): 30000, (dec, 'ARR'): 20000})

    def test_split_nothing_remaining_uses_order_value(self):
        groups = [
            {'key': 'A', 'remaining': 0, 'order_value': 75000, 'allows_excess': True},
            {'key': 'B', 'remaining': 0, 'order_value': 25000, 'allows_excess': True},
        ]
        dec = date(2026, 12, 1)
        self.assertEqual(allocation.allocate(groups, {dec: 1000}), {(dec, 'A'): 750, (dec, 'B'): 250})

    def test_split_excess_only_to_allowed_groups(self):
        """An amount above the total remaining goes only to groups that allow it."""
        groups = [
            {'key': 'TM', 'remaining': 10000, 'order_value': 40000, 'allows_excess': True},
            {'key': 'FIXED', 'remaining': 30000, 'order_value': 60000, 'allows_excess': False},
        ]
        dec = date(2026, 12, 1)
        result = allocation.allocate(groups, {dec: 50000})
        self.assertEqual(result, {(dec, 'TM'): 20000, (dec, 'FIXED'): 30000})
        kept_open = allocation.allocate(groups, {dec: 50000}, all_groups_excess=True)
        self.assertEqual(kept_open, {(dec, 'TM'): 14000, (dec, 'FIXED'): 36000})

    def test_split_rounding_goes_to_largest_share(self):
        groups = [
            {'key': 'A', 'remaining': 1, 'order_value': 1, 'allows_excess': False},
            {'key': 'B', 'remaining': 1, 'order_value': 1, 'allows_excess': False},
            {'key': 'C', 'remaining': 1, 'order_value': 1, 'allows_excess': False},
        ]
        months = [date(2026, 12, 1), add_months(date(2026, 12, 1), 1)]
        result = allocation.allocate(groups, {months[0]: 100.0, months[1]: 0.05})
        for month, expected in ((months[0], 100.0), (months[1], 0.05)):
            self.assertAlmostEqual(sum(v for (m, _k), v in result.items() if m == month), expected, places=2)
