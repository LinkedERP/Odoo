from datetime import date

from freezegun import freeze_time
from lxml import etree

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from .common import ForecastCommon

DEC, JAN, FEB = date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)


@tagged('post_install', '-at_install')
@freeze_time('2026-12-03 08:00:00')
class TestScreens(ForecastCommon):
    """Every menu, action and view of the app loads with data, for each role (OUT, NFR-01)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        rent = cls.expense_account.copy({'name': 'Rent (test)', 'code': '600940'})
        for month in (9, 10, 11):
            cls.post_expense(rent, 12000.0, date(2026, month, 5), partner=cls.vendor_a, lob=cls.lob_general)
        cls.order = cls.make_order([(cls.product_fixed, 1, 100000.0)])
        cls.quote = cls.make_order([(cls.product_fixed, 1, 5000.0)], confirm=False, validity='2026-12-05')
        cls.orphan = cls.make_order([(cls.product_fixed, 1, 100.0)], user=cls.outsider)
        cls.cycle = cls.run_cycle()
        cls.env['linked.forecast.entry'].with_user(cls.director_a).create({
            'name': 'Expected renewal', 'partner_id': cls.customer.id, 'account_id': cls.income_arr.id,
            'lob_id': cls.lob_arr.id, 'company_id': cls.company.id, 'owner_id': cls.director_a.id})
        review = cls.review_of(cls.cycle, cls.md)
        review.item_ids.with_user(cls.md).action_expense_accept()
        review.with_user(cls.md).action_submit()
        cls.budget = cls.env['linked.forecast.budget'].with_user(cls.md)._lf_generate(
            cls.company, date(2026, 3, 1), date(2027, 2, 28), cls.cycle)

    def _actions(self):
        data = self.env['ir.model.data'].sudo().search(
            [('module', '=', 'linked_forecast'), ('model', '=', 'ir.actions.act_window')])
        return self.env['ir.actions.act_window'].sudo().browse(data.mapped('res_id'))

    @staticmethod
    def _top_fields(arch):
        """Fields of a view, without those of embedded sub-views."""
        return sorted({
            node.get('name') for node in arch.xpath('//field[@name]')
            if not any(parent.tag == 'field' for parent in node.iterancestors())})

    def _load(self, action, user):
        Model = self.env[action.res_model].with_user(user).with_company(self.company)
        if not Model.has_access('read'):
            return 0
        context = safe_eval(action.context or '{}', {'uid': user.id, 'active_id': False})
        domain = safe_eval(action.domain or '[]', {'uid': user.id})
        Model = Model.with_context(**{k: v for k, v in context.items() if not k.startswith('search_default')})
        modes = [mode.strip() for mode in action.view_mode.split(',')]
        own = {mode: view_id for view_id, mode in action.views}  # the views the action names, else the default ones
        views = Model.get_views([(own.get(mode, False), mode) for mode in modes] + [(False, 'search')],
                                {'action_id': action.id})
        loaded = 0
        for mode in modes:
            arch = etree.fromstring(views['views'][mode]['arch'])
            names = [name for name in self._top_fields(arch) if name in Model._fields]
            if Model._transient:
                Model.default_get(names)
            elif mode == 'form':
                Model.search(domain, limit=3).read(names)
            else:
                loaded += len(Model.search_read(domain, names, limit=40))
                groupable = [n for n in names if Model._fields[n].store and Model._fields[n].type in ('many2one', 'selection')]
                if groupable:
                    Model.formatted_read_group(domain, groupby=groupable[:1], aggregates=['__count'])
        # Filters and groupings of the search view.
        search = etree.fromstring(views['views']['search']['arch'])
        for node in search.xpath('//filter[@domain]'):
            # The web client also supplies the companies ticked in the company switcher.
            Model.search_count(domain + safe_eval(node.get('domain'), {
                'uid': user.id, 'context_today': lambda: date(2026, 12, 3),
                'allowed_company_ids': self.company.ids}))
        return loaded

    def test_all_actions_load_for_the_managing_director(self):
        counts = {}
        for action in self._actions():
            with self.subTest(action=action.name):
                counts[action.get_external_id()[action.id]] = self._load(action, self.md)
        for xmlid in ('action_review_status', 'action_all_items', 'action_budgets', 'action_budget_lines',
                      'action_expenses', 'action_account_setup', 'action_events', 'action_cycles',
                      'action_forecast_analysis', 'action_order_exceptions', 'action_reasons',
                      'action_account_to_setup', 'action_entries'):
            self.assertTrue(counts.get('linked_forecast.%s' % xmlid), '%s shows no rows' % xmlid)

    def test_all_actions_load_for_a_director(self):
        counts = {}
        for action in self._actions():
            with self.subTest(action=action.name):
                counts[action.get_external_id()[action.id]] = self._load(action, self.director_a)
        self.assertEqual(counts['linked_forecast.action_my_items'], 3, 'Quote, order and entry.')
        self.assertEqual(counts['linked_forecast.action_entries'], 1)
        self.assertEqual(counts['linked_forecast.action_budgets'], 0, 'No access to budgets.')

    def test_item_forms_load_for_each_kind(self):
        Item = self.env['linked.forecast.item']
        arch = etree.fromstring(Item.get_views([(False, 'form')])['views']['form']['arch'])
        names = [name for name in self._top_fields(arch) if name in Item._fields]
        items = Item.search([('cycle_id', '=', self.cycle.id)])
        self.assertEqual(set(items.mapped('kind')), {'quote', 'order', 'entry', 'expense'})
        for item in items:
            with self.subTest(item=item.name):
                values = item.with_user(item.owner_id).read(names)[0]
                self.assertTrue(values['name'])
                item.with_user(item.owner_id).amount_ids.read(['month', 'amount', 'milestone_date'])

    def test_my_forecast_opens_the_review(self):
        action = self.env.ref('linked_forecast.action_my_review').with_user(self.director_a).with_context(
            allowed_company_ids=self.company.ids).run()
        review = self.review_of(self.cycle, self.director_a)
        self.assertEqual((action['res_model'], action['res_id']), ('linked.forecast.review', review.id))
        steps = review.with_user(self.director_a).with_context(lf_step=1).action_open_step()
        self.assertEqual(self.env['linked.forecast.item'].with_user(self.director_a).search(steps['domain']).order_id,
                         self.quote)
        nothing = self.env.ref('linked_forecast.action_my_review').with_user(self.director_b).with_context(
            allowed_company_ids=self.company.ids).run()
        self.assertFalse(nothing.get('res_id'))

    def test_respond_button_on_the_review(self):
        """The Respond button on a review line opens the item itself, for the director."""
        review = self.review_of(self.cycle, self.director_a).with_user(self.director_a)
        arch = etree.fromstring(review.get_views([(False, 'form')])['views']['form']['arch'])
        buttons = arch.xpath("//field[@name='item_ids']/list/button[@name='action_open_form']")
        self.assertEqual(len(buttons), 2)
        for item in review.item_ids:
            action = item.action_open_form()
            self.assertEqual((action['res_model'], action['res_id']), ('linked.forecast.item', item.id))
        other = self.review_of(self.cycle, self.md).item_ids[:1]
        with self.assertRaises(AccessError):
            other.with_user(self.director_a).action_open_form()

    def test_dropdowns_open_for_a_director(self):
        """Every editable many2one on the forms a director uses can be searched by that director."""
        user = self.director_a
        review = self.review_of(self.cycle, user)
        order_item = review.item_ids.filtered(lambda i: i.order_id == self.order)
        quote_item = review.item_ids.filtered(lambda i: i.order_id == self.quote)
        entry = self.env['linked.forecast.entry'].search([('owner_id', '=', user.id)], limit=1)
        # An expense line of the director, so that the expense part of the item form is covered.
        line = self.env['linked.forecast.expense'].search([('company_id', '=', self.company.id)], limit=1)
        line.account_setup_id.with_user(self.md).write({'owner_id': user.id})
        expense_item = review.item_ids.filtered(lambda i: i.expense_id == line)
        self.assertTrue(order_item and quote_item and entry and expense_item)
        records = [
            order_item, expense_item, entry,
            self.env['linked.forecast.close.order'].with_user(user).create({
                'item_id': order_item.id, 'reason_id': self.reason_close.id}),
            self.env['linked.forecast.quote.action'].with_user(user).create({
                'item_id': quote_item.id, 'action': 'cancel'}),
        ]
        searched = set()
        for record in records:
            record = record.with_user(user).with_company(self.company)
            arch = etree.fromstring(record.get_views([(False, 'form')])['views']['form']['arch'])
            for node in arch.xpath('//field[@name]'):
                if any(parent.tag == 'field' for parent in node.iterancestors()):
                    continue
                field = record._fields.get(node.get('name'))
                if not field or field.type != 'many2one' or node.get('readonly') in ('1', 'True'):
                    continue
                if field.readonly and not field.related:
                    continue
                text = node.get('domain') or (field.domain if isinstance(field.domain, str) else '') or '[]'
                values = {'uid': user.id}
                for name, other in record._fields.items():
                    if name in text:
                        value = record[name]
                        values[name] = value.id if other.type == 'many2one' else (
                            value.ids if other.relational else value)
                with self.subTest(model=record._name, field=field.name, comodel=field.comodel_name):
                    Comodel = self.env[field.comodel_name].with_user(user).with_company(self.company)
                    Comodel.name_search('', safe_eval(text, values), limit=5)
                    searched.add(field.comodel_name)
        self.assertTrue({'linked.forecast.reason', 'account.account', 'account.analytic.account',
                         'res.partner', 'sale.order'} <= searched, searched)
        lobs = self.env['account.analytic.account'].with_user(user).name_search(
            '', [('plan_id', 'child_of', self.company.lf_lob_plan_id.id)])
        self.assertEqual(len(lobs), 3)

    def test_lob_must_belong_to_the_plan(self):
        other_plan = self.env['account.analytic.plan'].create({'name': 'Departments (test)'})
        department = self.env['account.analytic.account'].create({'name': 'Finance', 'plan_id': other_plan.id})
        with self.assertRaises(ValidationError):
            self.env['linked.forecast.entry'].with_user(self.director_a).create({
                'name': 'Wrong LOB', 'partner_id': self.customer.id, 'account_id': self.income_arr.id,
                'lob_id': department.id, 'company_id': self.company.id, 'owner_id': self.director_a.id})
        self.review_of(self.cycle, self.md).with_user(self.md)._lf_reopen('Change of LOB')
        line = self.env['linked.forecast.expense'].search([('company_id', '=', self.company.id)], limit=1)
        with self.assertRaises(ValidationError):
            line.with_user(self.md).write({'lob_id': department.id})

    def test_lob_of_another_company_is_refused(self):
        """DC-04: each company holds its own LOB accounts in the one LOB plan."""
        other = self.setup_other_company()['company']
        Analytic = self.env['account.analytic.account']
        foreign = Analytic.create({'name': 'PS (other company)', 'plan_id': self.plan.id, 'company_id': other.id})
        own = Analytic.create({'name': 'PS (own company)', 'plan_id': self.plan.id, 'company_id': self.company.id})
        Entry = self.env['linked.forecast.entry'].with_user(self.director_a)
        values = {'name': 'Company LOB', 'partner_id': self.customer.id, 'account_id': self.income_arr.id,
                  'company_id': self.company.id, 'owner_id': self.director_a.id}
        with self.assertRaises(ValidationError):
            Entry.create(dict(values, lob_id=foreign.id))
        entry = Entry.create(dict(values, lob_id=own.id))
        # The dropdown offers the LOBs of the company and those shared by all companies.
        domain = safe_eval(Entry._fields['lob_id'].domain, {
            'lob_plan_id': self.plan.id, 'company_id': entry.company_id.id})
        offered = Analytic.sudo().search(domain)
        self.assertIn(own, offered)
        self.assertIn(self.lob_ps, offered)
        self.assertNotIn(foreign, offered)

    def test_visible_menus_can_be_opened(self):
        """A menu that a role can see leads to a model that the role can read."""
        Menu = self.env['ir.ui.menu']
        root = self.env.ref('linked_forecast.menu_root')
        for user in (self.md, self.director_a):
            visible = Menu.with_user(user)._visible_menu_ids()
            menus = Menu.sudo().search([('id', 'child_of', root.id), ('id', 'in', list(visible))])
            for menu in menus.filtered(lambda m: m.action and m.action._name == 'ir.actions.act_window'):
                with self.subTest(user=user.login, menu=menu.complete_name):
                    Model = self.env[menu.action.res_model].with_user(user)
                    self.assertTrue(Model.has_access('create' if Model._transient else 'read'))

    def test_menus_by_role(self):
        Menu = self.env['ir.ui.menu']
        root = self.env.ref('linked_forecast.menu_root')
        budgets = self.env.ref('linked_forecast.menu_budgets')
        config = self.env.ref('linked_forecast.menu_config')
        my = self.env.ref('linked_forecast.menu_my')
        visible = {user: Menu.with_user(user)._visible_menu_ids()
                   for user in (self.director_a, self.md, self.outsider)}
        self.assertIn(my.id, visible[self.director_a])
        self.assertNotIn(budgets.id, visible[self.director_a])
        self.assertNotIn(config.id, visible[self.director_a])
        self.assertIn(budgets.id, visible[self.md])
        self.assertIn(config.id, visible[self.md])
        self.assertNotIn(root.id, visible[self.outsider], 'ACC-02: no menu without a forecasting group.')

    def test_reminder_email_content(self):
        template = self.env.ref('linked_forecast.mail_template_review_reminder')
        review = self.review_of(self.cycle, self.director_a)
        values = template._generate_template(
            review.ids, ['subject', 'body_html', 'email_to', 'partner_to'])[review.id]
        self.assertIn('Dec 2026', values['subject'])
        self.assertIn(self.director_a.name, values['body_html'])
        self.assertEqual(values['partner_ids'], self.director_a.partner_id.ids)
        mail = self.env['mail.mail'].sudo().search(
            [('model', '=', 'linked.forecast.review'), ('res_id', '=', review.id)], limit=1)
        self.assertEqual(mail.recipient_ids, self.director_a.partner_id, 'The reminder goes to the director.')

    def test_sale_order_forecast_tab(self):
        Order = self.env['sale.order'].with_user(self.director_a)
        views = Order.get_views([(False, 'form')])
        self.assertIn('lf_include_in_budget', views['views']['form']['arch'])
        action = self.order.with_user(self.director_a).action_lf_open_forecast()
        self.assertEqual(action['res_id'], self.item_of(self.cycle, self.director_a, self.order).id)

    def test_settings_screen(self):
        Settings = self.env['res.config.settings'].with_user(self.env.user)
        settings = Settings.create({})
        self.assertEqual(settings.lf_average_months, 3)
        self.assertEqual(settings.lf_default_md_id, self.md)
        settings.lf_average_months = 6
        settings.execute()
        self.assertEqual(self.company.lf_average_months, 6)
