from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services import order_figures

STEPS = [
    (1, 'Quotes'),
    (2, 'Overbilled orders'),
    (3, 'Delivered, not invoiced'),
    (4, 'Not fully invoiced'),
    (5, 'Fully invoiced, still open'),
    (6, 'No sales order'),
    (7, 'Expenses'),
]


class LinkedForecastReview(models.Model):
    _name = 'linked.forecast.review'
    _description = 'Forecast Review'
    _order = 'month desc, user_id'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    cycle_id = fields.Many2one('linked.forecast.cycle', required=True, index=True, readonly=True, ondelete='restrict')
    company_id = fields.Many2one(related='cycle_id.company_id', store=True, index=True)
    month = fields.Date(related='cycle_id.month', store=True)
    date_due = fields.Date(related='cycle_id.date_due')
    cutoff_date = fields.Date(related='cycle_id.cutoff_date')
    cycle_state = fields.Selection(related='cycle_id.state', string='Cycle Status')
    user_id = fields.Many2one('res.users', string='Director', required=True, index=True, readonly=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('submitted', 'Submitted'), ('reopened', 'Reopened'),
    ], default='draft', required=True, readonly=True, index=True)
    version = fields.Integer(readonly=True, help='Raised by one at each submission.')
    submitted_by = fields.Many2one('res.users', readonly=True)
    submitted_on = fields.Datetime(readonly=True)
    is_late = fields.Boolean(string='Late', readonly=True)
    reopen_reason = fields.Text(readonly=True)
    last_reminder_date = fields.Date(readonly=True)
    item_ids = fields.One2many('linked.forecast.item', 'review_id', string='Items')
    submission_ids = fields.One2many('linked.forecast.submission', 'review_id', string='Submissions')
    open_count = fields.Integer(string='Outstanding', compute='_compute_counts', store=True)
    total_count = fields.Integer(string='Number of Items', compute='_compute_counts', store=True)
    progress = fields.Float(compute='_compute_counts', store=True, aggregator='avg')
    is_overdue = fields.Boolean(compute='_compute_is_overdue', search='_search_is_overdue')
    step1_open = fields.Integer(compute='_compute_counts', store=True)
    step1_total = fields.Integer(compute='_compute_counts', store=True)
    step2_open = fields.Integer(compute='_compute_counts', store=True)
    step2_total = fields.Integer(compute='_compute_counts', store=True)
    step3_open = fields.Integer(compute='_compute_counts', store=True)
    step3_total = fields.Integer(compute='_compute_counts', store=True)
    step4_open = fields.Integer(compute='_compute_counts', store=True)
    step4_total = fields.Integer(compute='_compute_counts', store=True)
    step5_open = fields.Integer(compute='_compute_counts', store=True)
    step5_total = fields.Integer(compute='_compute_counts', store=True)
    step6_open = fields.Integer(compute='_compute_counts', store=True)
    step6_total = fields.Integer(compute='_compute_counts', store=True)
    step7_open = fields.Integer(compute='_compute_counts', store=True)
    step7_total = fields.Integer(compute='_compute_counts', store=True)
    warning_text = fields.Text(compute='_compute_warning_text')

    _cycle_user_unique = models.Constraint(
        'UNIQUE(cycle_id, user_id)', 'A review already exists for this director and cycle.')

    @api.depends('cycle_id.name', 'user_id.name')
    def _compute_name(self):
        for review in self:
            review.name = '%s - %s' % (review.cycle_id.name or '', review.user_id.name or '')

    @api.depends('item_ids.done', 'item_ids.step')
    def _compute_counts(self):
        for review in self:
            items = review.item_ids
            values = {'total_count': len(items), 'open_count': len(items.filtered(lambda i: not i.done))}
            values['progress'] = 100.0 * (values['total_count'] - values['open_count']) / values['total_count'] \
                if values['total_count'] else 100.0
            for step, _label in STEPS:
                step_items = items.filtered(lambda i, s=step: i.step == s)
                values['step%d_total' % step] = len(step_items)
                values['step%d_open' % step] = len(step_items.filtered(lambda i: not i.done))
            review.update(values)

    def _compute_is_overdue(self):
        for review in self:
            today = review.company_id._lf_today()
            review.is_overdue = bool(
                review.state != 'submitted' and review.cycle_id.state == 'open'
                and review.date_due and today > review.date_due)

    def _search_is_overdue(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise UserError(_('Unsupported search on overdue reviews.'))
        today = fields.Date.context_today(self)
        domain = fields.Domain([
            ('state', '!=', 'submitted'), ('cycle_id.state', '=', 'open'), ('cycle_id.date_due', '<', today)])
        return domain if (operator == '=') == value else ~domain

    def _compute_warning_text(self):
        for review in self:
            review.warning_text = '\n'.join(review._lf_cost_warnings()) or False

    # ------------------------------------------------------------------
    # Access
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Reviews are opened by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        # Status, version and dates change only through the actions of the
        # review, so that they cannot be altered through the API (NFR-03).
        if not self.env.su:
            raise AccessError(_('A review is changed only through its actions.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise AccessError(_('A review cannot be deleted.'))
        return super().unlink()

    def _lf_check_editable(self):
        """Submitted forecasts are read-only until reopened (CYC-08)."""
        for review in self:
            if review.state == 'submitted':
                raise UserError(_(
                    'The review of %(user)s for %(cycle)s is submitted. '
                    'A Managing Director must reopen it before it can be changed.',
                    user=review.user_id.name, cycle=review.cycle_id.name))
            if review.cycle_id.state != 'open':
                raise UserError(_('The cycle %s is closed.', review.cycle_id.name))

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    @api.model
    def action_open_my_review(self):
        """Open the current review of the user, with live Odoo data (ODO-01)."""
        company = self.env.company
        review = self.search([
            ('user_id', '=', self.env.uid), ('company_id', '=', company.id),
            ('cycle_id.state', '=', 'open')], limit=1)
        if not review:
            return {
                'type': 'ir.actions.act_window',
                'name': _('My Forecast'),
                'res_model': 'linked.forecast.review',
                'view_mode': 'list,form',
                'domain': [('user_id', '=', self.env.uid)],
                'help': _('<p class="o_view_nocontent_smiling_face">No review is open for you in %s.</p>',
                          company.name),
            }
        review._lf_refresh()
        return review._lf_form_action()

    def _lf_form_action(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.name,
            'res_model': 'linked.forecast.review',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
        }

    def action_open_step(self):
        self.ensure_one()
        step = self.env.context.get('lf_step')
        domain = [('review_id', '=', self.id)]
        if step:
            domain.append(('step', '=', int(step)))
        name = dict(STEPS).get(int(step)) if step else _('Items')
        return {
            'type': 'ir.actions.act_window',
            'name': '%s: %s' % (self.name, name),
            'res_model': 'linked.forecast.item',
            'view_mode': 'list,form',
            'domain': domain,
            'context': {'search_default_open': 0, 'create': False},
        }

    def action_refresh(self):
        self._lf_check_editable()
        for review in self:
            review.company_id._lf_check_owner_or_md(review.user_id)
        self._lf_refresh()
        return True

    def action_add_entry(self):
        self.ensure_one()
        self._lf_check_editable()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Income without a sales order'),
            'res_model': 'linked.forecast.entry',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_owner_id': self.user_id.id,
                'default_company_id': self.company_id.id,
            },
        }

    def action_open_reopen(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Reopen review'),
            'res_model': 'linked.forecast.reopen',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_review_id': self.id},
        }

    # ------------------------------------------------------------------
    # Refresh from Odoo (6.3)
    # ------------------------------------------------------------------
    def _lf_refresh(self, today=None):
        """Bring the items of draft and reopened reviews in line with Odoo."""
        for review in self.sudo():
            if review.state == 'submitted' or review.cycle_id.state != 'open':
                continue
            review._lf_refresh_one(today or review.company_id._lf_today())

    def _lf_refresh_one(self, today):
        self.ensure_one()
        env = self.env
        company, cycle, owner = self.company_id, self.cycle_id, self.user_id
        Item = env['linked.forecast.item'].sudo()
        Order = env['sale.order'].sudo()

        existing = {item.order_id.id: item for item in self.item_ids if item.order_id}
        candidates = Order.search([
            ('company_id', '=', company.id), ('user_id', '=', owner.id),
            ('state', 'in', ('draft', 'sent', 'sale'))])
        tracked = Order.browse(list(existing)) | candidates
        figures = order_figures.compute(env, tracked, cycle.cutoff_date)

        qualifying = Order
        completed = {}
        for order in candidates:
            if order.state == 'sale':
                completed[order.id] = order._lf_is_completed()
                # ORD-01 and ORD-14: a Completed order stays only while it
                # carries an amount invoiced in the current month.
                if completed[order.id] and not figures[order.id]['invoiced_current']:
                    continue
            qualifying |= order

        touched = Item
        for order in qualifying:
            values = Item._lf_order_values(order, figures[order.id], today, completed.get(order.id, False))
            item = existing.get(order.id)
            if item:
                kind_changed = item.kind != values['kind']
                item.write(values)
                if kind_changed:
                    item._lf_prefill()
            else:
                values['review_id'] = self.id
                item = Item.create(values)
                item._lf_prefill()
            item._lf_sync_milestones()
            touched |= item

        for order_id, item in existing.items():
            if item in touched:
                continue
            order = item.order_id
            if order.state == 'cancel':
                item.amount_ids.unlink()
                if order.lf_include_in_budget:
                    order.lf_include_in_budget = False
            if item._lf_has_response():
                if order_id in figures:
                    item.write(Item._lf_order_values(
                        order, figures[order_id], today, order.state == 'sale' and order._lf_is_completed(),
                        keep_step=True))
            else:
                item.unlink()

        # Entries without a sales order (FCT-11)
        entries = env['linked.forecast.entry'].sudo().search([
            ('company_id', '=', company.id), ('owner_id', '=', owner.id), ('state', '=', 'active')])
        entry_items = {item.entry_id.id: item for item in self.item_ids.exists() if item.entry_id}
        for entry in entries:
            item = entry_items.get(entry.id)
            if not item:
                item = Item.create({
                    'review_id': self.id, 'kind': 'entry', 'entry_id': entry.id, 'step': 6,
                    'currency_id': entry.currency_id.id, 'is_required': True,
                })
                item._lf_prefill()
            elif item.currency_id != entry.currency_id:
                item.currency_id = entry.currency_id
        for entry_id, item in entry_items.items():
            if entry_id not in entries.ids and not item.entry_response:
                item.unlink()

        # Expense lines (EXP-18)
        expenses = env['linked.forecast.expense'].sudo().search([
            ('company_id', '=', company.id), ('owner_id', '=', owner.id),
            ('account_setup_id.in_scope', '=', True)])
        expenses._lf_refresh_actuals(cycle)
        expense_items = {item.expense_id.id: item for item in self.item_ids.exists() if item.expense_id}
        for expense in expenses:
            item = expense_items.get(expense.id)
            if not item:
                item = Item.create({
                    'review_id': self.id, 'kind': 'expense', 'expense_id': expense.id, 'step': 7,
                    'is_required': True,
                })
        for expense_id, item in expense_items.items():
            if expense_id not in expenses.ids:
                item.unlink()

        items = self.item_ids.exists()
        items.filtered(lambda i: i.kind == 'expense')._lf_sync_expense_amounts()
        items._lf_recheck()

    # ------------------------------------------------------------------
    # Warnings (EXP-19)
    # ------------------------------------------------------------------
    def _lf_cost_warnings(self):
        """Resale income forecast on a LOB without cost of sales in the same quarter."""
        self.ensure_one()
        return self.env['linked.forecast.submission']._lf_cost_warnings(self)

    # ------------------------------------------------------------------
    # Submission (8.1)
    # ------------------------------------------------------------------
    def action_submit(self):
        for review in self:
            review._lf_check_editable()
            review.company_id._lf_check_owner_or_md(review.user_id)
            review._lf_refresh()
            self.env['linked.forecast.submission']._lf_submit(review)
        return True

    def _lf_reopen(self, reason):
        """Reopen a submitted review; its last submission stays current (CYC-08)."""
        for review in self:
            review.company_id._lf_check_md()
            if review.state != 'submitted':
                raise UserError(_('Only a submitted review can be reopened.'))
            if review.cycle_id.state != 'open':
                raise UserError(_('The cycle %s is closed.', review.cycle_id.name))
            if not (reason or '').strip():
                raise UserError(_('A reason is required to reopen a review.'))
            review.sudo().write({'state': 'reopened', 'reopen_reason': reason})
            self.env['linked.forecast.event']._lf_log(
                'review_reopened', review, owner=review.user_id, note=reason, cycle=review.cycle_id)
            review._lf_refresh()
