from datetime import date

from odoo import Command, fields
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class ForecastCommon(AccountTestInvoicingCommon):
    """Company with a March to February financial year, two directors and a Managing Director."""

    @classmethod
    def get_default_groups(cls):
        # The set-up user prepares orders, projects and forecasting set-up.
        return (
            super().get_default_groups()
            | cls.quick_ref('sales_team.group_sale_manager')
            | cls.quick_ref('project.group_project_manager')
            | cls.quick_ref('linked_forecast.group_forecast_md')
        )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data['company']
        cls.currency = cls.company.currency_id

        completed_field = cls.env['ir.model.fields'].create({
            'name': 'x_lf_completed', 'field_description': 'Completed (test)',
            'model_id': cls.env['ir.model']._get_id('sale.order'), 'ttype': 'boolean', 'state': 'manual',
        })
        cls.plan = cls.env['account.analytic.plan'].create({'name': 'Line of Business (test)'})
        Analytic = cls.env['account.analytic.account']
        cls.lob_ps = Analytic.create({'name': 'PS', 'plan_id': cls.plan.id, 'company_id': False})
        cls.lob_arr = Analytic.create({'name': 'ARR', 'plan_id': cls.plan.id, 'company_id': False})
        cls.lob_general = Analytic.create({'name': 'General', 'plan_id': cls.plan.id, 'company_id': False})

        Users = cls.env['res.users'].with_context(no_reset_password=True, mail_create_nolog=True)
        director = cls.env.ref('linked_forecast.group_forecast_director')
        md = cls.env.ref('linked_forecast.group_forecast_md')

        def make_user(login, group):
            return Users.create({
                'name': login.replace('_', ' ').title(), 'login': login, 'email': '%s@example.com' % login,
                'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)],
                'group_ids': [Command.set([group.id])],
            })

        cls.director_a = make_user('lf_director_a', director)
        cls.director_b = make_user('lf_director_b', director)
        cls.md = make_user('lf_md', md)
        cls.outsider = Users.create({
            'name': 'Outsider', 'login': 'lf_outsider', 'email': 'lf_outsider@example.com',
            'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id])],
        })

        cls.company.write({
            'fiscalyear_last_month': '2', 'fiscalyear_last_day': 28,
            'lf_enabled': True, 'lf_completed_field_id': completed_field.id,
            'lf_lob_plan_id': cls.plan.id, 'lf_default_lob_id': cls.lob_general.id,
            'lf_default_md_id': cls.md.id, 'lf_average_months': 3,
        })

        cls.income_ps = cls.company_data['default_account_revenue']
        cls.income_arr = cls.income_ps.copy({'name': 'ARR Income (test)', 'code': '400900'})
        cls.expense_account = cls.company_data['default_account_expense']
        cls.customer = cls.env['res.partner'].create({'name': 'Forecast Customer'})
        cls.vendor_a = cls.env['res.partner'].create({'name': 'Forecast Vendor A'})
        cls.vendor_b = cls.env['res.partner'].create({'name': 'Forecast Vendor B'})

        def make_product(name, invoice_policy, service_type, account):
            return cls.env['product.product'].create({
                'name': name, 'type': 'service', 'invoice_policy': invoice_policy,
                'service_type': service_type, 'list_price': 100.0, 'taxes_id': False,
                'property_account_income_id': account.id,
            })

        cls.product_tm = make_product('T and M service', 'delivery', 'timesheet', cls.income_ps)
        cls.product_manual = make_product('Manual delivery service', 'delivery', 'manual', cls.income_ps)
        cls.product_milestone = make_product('Milestone service', 'delivery', 'milestones', cls.income_ps)
        cls.product_fixed = make_product('Fixed price service', 'order', 'manual', cls.income_ps)
        cls.product_fixed_arr = make_product('Fixed price licence', 'order', 'manual', cls.income_arr)

        cls.Cycle = cls.env['linked.forecast.cycle']
        cls.Item = cls.env['linked.forecast.item']
        cls.reason_nil = cls.env.ref('linked_forecast.reason_nil_no_billing')
        cls.reason_short = cls.env.ref('linked_forecast.reason_short_hours')
        cls.reason_close = cls.env.ref('linked_forecast.reason_close_complete')

    # ------------------------------------------------------------------
    @classmethod
    def make_order(cls, lines, user=None, confirm=True, lob=None, validity=None, currency=None):
        """:param lines: list of (product, quantity, price) or (product, quantity, price, lob)"""
        values = {
            'partner_id': cls.customer.id,
            'user_id': (user or cls.director_a).id,
            'company_id': cls.company.id,
            'validity_date': validity,
            'order_line': [],
        }
        if currency:
            pricelist = cls.env['product.pricelist'].create({
                'name': 'Test %s' % currency.name, 'currency_id': currency.id, 'company_id': cls.company.id})
            values['pricelist_id'] = pricelist.id
        for line in lines:
            product, quantity, price = line[:3]
            line_lob = line[3] if len(line) > 3 else (lob or cls.lob_ps)
            values['order_line'].append(Command.create({
                'product_id': product.id, 'product_uom_qty': quantity, 'price_unit': price,
                'tax_ids': False,
                'analytic_distribution': {str(line_lob.id): 100} if line_lob else False,
            }))
        order = cls.env['sale.order'].create(values)
        if confirm:
            order.action_confirm()
        return order

    @classmethod
    def invoice(cls, order, day, post=True, quantities=None):
        """Invoice an order with an accounting date; ``quantities`` maps products to quantities."""
        day = fields.Date.to_date(day)
        if quantities:
            for line in order.order_line:
                if line.product_id in quantities and line.product_id.invoice_policy == 'delivery':
                    line.qty_delivered = line.qty_delivered + quantities[line.product_id]
        move = order._create_invoices()
        if quantities:
            for inv_line in move.invoice_line_ids:
                if inv_line.product_id in quantities:
                    inv_line.quantity = quantities[inv_line.product_id]
                else:
                    inv_line.unlink()
        move.write({'invoice_date': day, 'date': day})
        if post:
            move.action_post()
        return move

    @classmethod
    def post_expense(cls, account, amount, day, partner=None, lob=None):
        """Post a vendor-side journal entry on an expense account."""
        day = fields.Date.to_date(day)
        counterpart = cls.company_data['default_account_payable']
        move = cls.env['account.move'].create({
            'move_type': 'entry', 'date': day, 'journal_id': cls.company_data['default_journal_misc'].id,
            'line_ids': [
                Command.create({
                    'account_id': account.id, 'partner_id': partner.id if partner else False,
                    'debit': amount if amount > 0 else 0.0, 'credit': -amount if amount < 0 else 0.0,
                    'analytic_distribution': {str(lob.id): 100} if lob else False,
                }),
                Command.create({
                    'account_id': counterpart.id, 'partner_id': partner.id if partner else False,
                    'debit': -amount if amount < 0 else 0.0, 'credit': amount if amount > 0 else 0.0,
                }),
            ],
        })
        move.action_post()
        return move

    @classmethod
    def run_cycle(cls):
        """Run the hourly job for the test company at the current (frozen) time."""
        # The scheduled job runs as the superuser.
        return cls.Cycle.sudo()._lf_process_company(cls.company).with_env(cls.env)

    @classmethod
    def review_of(cls, cycle, user):
        return cycle.review_ids.filtered(lambda r: r.user_id == user)

    @classmethod
    def item_of(cls, cycle, user, record):
        review = cls.review_of(cycle, user)
        field = {'sale.order': 'order_id', 'linked.forecast.entry': 'entry_id',
                 'linked.forecast.expense': 'expense_id'}[record._name]
        return review.item_ids.filtered(lambda i: i[field] == record)

    @classmethod
    def set_amounts(cls, item, mapping, user=None):
        """Enter monthly amounts as the owner of the item would."""
        item = item.with_user(user or item.owner_id)
        rows = {a.month: a for a in item.amount_ids if not a.milestone_id}
        Amount = cls.env['linked.forecast.amount'].with_user(user or item.owner_id)
        for month, value in mapping.items():
            month = fields.Date.to_date(month)
            if month in rows:
                rows[month].amount = value
            else:
                Amount.create({'item_id': item.id, 'month': month, 'amount': value})

    @staticmethod
    def d(text):
        return date.fromisoformat(text)
