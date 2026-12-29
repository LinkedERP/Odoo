import logging
from datetime import datetime, time, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from ..services.dates import add_months, month_label, month_start

_logger = logging.getLogger(__name__)

REMINDER_DAYS = (5, 8)


class LinkedForecastCycle(models.Model):
    _name = 'linked.forecast.cycle'
    _description = 'Forecast Review Cycle'
    _order = 'month desc, id desc'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    month = fields.Date(required=True, readonly=True, help='First day of the month.')
    cutoff_date = fields.Date(required=True, readonly=True, help='Last day of the previous month (BR-03).')
    date_due = fields.Date(string='Due Date', readonly=True)
    state = fields.Selection([('open', 'Open'), ('closed', 'Closed')], default='open', required=True, readonly=True)
    review_ids = fields.One2many('linked.forecast.review', 'cycle_id', string='Reviews')
    review_count = fields.Integer(compute='_compute_counts')
    submitted_count = fields.Integer(compute='_compute_counts')

    _company_month_unique = models.Constraint(
        'UNIQUE(company_id, month)', 'A cycle already exists for this company and month.')

    @api.depends('month', 'company_id')
    def _compute_name(self):
        for cycle in self:
            cycle.name = month_label(cycle.month) if cycle.month else False

    @api.depends('review_ids.state')
    def _compute_counts(self):
        for cycle in self:
            cycle.review_count = len(cycle.review_ids)
            cycle.submitted_count = len(cycle.review_ids.filtered(lambda r: r.state == 'submitted'))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Cycles are opened by the app.'))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError(_('A cycle is changed only by the app.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise AccessError(_('A cycle cannot be deleted.'))
        return super().unlink()

    # ------------------------------------------------------------------
    # Working days and due date (CYC-02, 6.1)
    # ------------------------------------------------------------------
    @api.model
    def _lf_is_working_day(self, company, day):
        """False on a non-working day of the calendar or a company-wide leave."""
        calendar = company.sudo().resource_calendar_id
        if not calendar:
            return day.weekday() < 5
        start = datetime.combine(day, time.min)
        end = datetime.combine(day, time.max)
        unusual = calendar._get_unusual_days(start, end, company_id=company)
        return not unusual.get(fields.Date.to_string(day), False)

    @api.model
    def _lf_due_date(self, company, month):
        day = month.replace(day=10)
        while day.day > 1 and not self._lf_is_working_day(company, day):
            day -= timedelta(days=1)
        return day

    # ------------------------------------------------------------------
    # Hourly job (6.1): safe to run repeatedly
    # ------------------------------------------------------------------
    @api.model
    def _cron_run(self):
        companies = self.env['res.company'].sudo().search([('lf_enabled', '=', True)])
        for company in companies:
            try:
                with self.env.cr.savepoint():
                    self.with_company(company)._lf_process_company(company)
            except Exception as error:  # noqa: BLE001 one company must not stop the others
                _logger.exception('Forecasting job failed for company %s', company.name)
                self.env['linked.forecast.event']._lf_log(
                    'job_error', company, company=company,
                    note='%s: %s' % (type(error).__name__, error))

    @api.model
    def _lf_process_company(self, company, now=None):
        today = company._lf_today(now)
        cycle = self._lf_open_cycle(company, today)
        self.env['linked.forecast.account']._lf_sync_company(company, cycle)
        cycle._lf_ensure_reviews()
        cycle.review_ids.filtered(lambda r: r.state != 'submitted')._lf_refresh(today=today)
        cycle._lf_send_reminders(today)
        return cycle

    @api.model
    def _lf_open_cycle(self, company, today):
        """Create the cycle of the month if it does not exist."""
        month = month_start(today)
        Cycle = self.sudo()
        cycle = Cycle.search([('company_id', '=', company.id), ('month', '=', month)], limit=1)
        if not cycle:
            Cycle.search([('company_id', '=', company.id), ('state', '=', 'open')]).state = 'closed'
            cycle = Cycle.create({
                'company_id': company.id,
                'month': month,
                'cutoff_date': month - timedelta(days=1),
            })
            self.env['linked.forecast.event']._lf_log('cycle_opened', cycle, company=company, cycle=cycle)
        due = self._lf_due_date(company, month)
        if cycle.date_due != due:
            cycle.date_due = due
        return cycle

    def _lf_owner_ids(self):
        """Users with open items in the company of the cycle (CYC-01)."""
        self.ensure_one()
        company = self.company_id
        env = self.env
        users = env['sale.order']._lf_forecast_users().filtered(lambda u: company in u.company_ids)
        owner_ids = set()
        if users:
            Order = env['sale.order'].sudo()
            order_domain = [('company_id', '=', company.id), ('state', 'in', ('draft', 'sent', 'sale')),
                            ('user_id', 'in', users.ids)]
            for [user] in Order._read_group(order_domain, ['user_id']):
                owner_ids.add(user.id)
            for model, field in (('linked.forecast.entry', 'owner_id'), ('linked.forecast.expense', 'owner_id')):
                for [user] in env[model].sudo()._read_group(
                        [('company_id', '=', company.id), (field, 'in', users.ids),
                         ('state', '=', 'active') if model.endswith('entry') else ('active', '=', True)],
                        [field]):
                    owner_ids.add(user.id)
        return owner_ids

    def _lf_ensure_reviews(self):
        Review = self.env['linked.forecast.review'].sudo()
        for cycle in self:
            existing = set(cycle.review_ids.user_id.ids)
            missing = cycle._lf_owner_ids() - existing
            if missing:
                Review.create([{'cycle_id': cycle.id, 'user_id': user_id} for user_id in sorted(missing)])

    # ------------------------------------------------------------------
    # Reminders (CYC-03)
    # ------------------------------------------------------------------
    def _lf_reminder_due(self, today):
        """True if a reminder falls on this day, apart from the opening reminder."""
        self.ensure_one()
        if today.day in REMINDER_DAYS or today == self.date_due:
            return True
        return bool(self.date_due and today > self.date_due
                    and self._lf_is_working_day(self.company_id, today))

    def _lf_send_reminders(self, today):
        template = self.env.ref('linked_forecast.mail_template_review_reminder', raise_if_not_found=False)
        for cycle in self:
            if cycle.state != 'open' or month_start(today) != cycle.month:
                continue
            scheduled = cycle._lf_reminder_due(today)
            for review in cycle.review_ids.sudo():
                if review.state == 'submitted' or review.last_reminder_date == today:
                    continue
                # The opening reminder is sent once, on the first run for the review.
                if not scheduled and review.last_reminder_date:
                    continue
                if template and review.user_id.email:
                    template.sudo().send_mail(review.id, force_send=False)
                review.last_reminder_date = today

    def action_open_reviews(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Reviews'),
            'res_model': 'linked.forecast.review',
            'view_mode': 'list,form',
            'domain': [('cycle_id', '=', self.id)],
        }
