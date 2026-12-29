from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

ENGAGEMENT_TYPES = [
    ('tm', 'Time and material'),
    ('milestone', 'Milestone'),
    ('fixed', 'Fixed price upfront'),
    ('recurring', 'Recurring/SLA'),
]


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    lf_include_in_budget = fields.Boolean(
        string='Include in Budget', copy=False,
        help='A quote is left out of the budget unless it is included (QUO-09).')
    lf_item_ids = fields.One2many('linked.forecast.item', 'order_id', string='Forecast Items')
    lf_submission_line_ids = fields.One2many(
        'linked.forecast.submission.line', 'order_id', string='Submitted Forecast',
        domain=[('state', '=', 'current')])
    lf_exception = fields.Boolean(
        string='Forecast Exception', compute='_compute_lf_exception', search='_search_lf_exception',
        help='Open quote or order without a salesperson in a forecasting group (ACC-06).')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                vals.pop('lf_include_in_budget', None)
        return super().create(vals_list)

    def write(self, vals):
        # The decision is taken on the forecast item, where it is logged (ODO-09).
        if 'lf_include_in_budget' in vals and not self.env.su:
            raise UserError(_('A quote is included in the budget, or removed from it, on its forecast item.'))
        return super().write(vals)

    # ------------------------------------------------------------------
    # Completed flag (company setting, DC-05)
    # ------------------------------------------------------------------
    def _lf_completed_field(self):
        self.ensure_one()
        field = self.company_id.sudo().lf_completed_field_id
        if not field or field.name not in self._fields:
            return None, None
        return field.name, field.ttype

    def _lf_is_completed(self):
        self.ensure_one()
        name, ttype = self._lf_completed_field()
        if not name:
            return False
        value = self.sudo()[name]
        if ttype == 'boolean':
            return bool(value)
        return bool(value) and value == self.company_id.sudo().lf_completed_value

    def _lf_set_completed(self):
        """Set the Completed field with elevated rights; the caller has checked ownership."""
        self.ensure_one()
        name, ttype = self._lf_completed_field()
        if not name:
            raise UserError(_(
                'No Completed field is selected in the Forecasting settings of %s.',
                self.company_id.name))
        value = True if ttype == 'boolean' else self.company_id.sudo().lf_completed_value
        if not value:
            raise UserError(_('No Completed value is set in the Forecasting settings.'))
        self.sudo().write({name: value})

    @api.model
    def _lf_open_domain(self, company):
        """Confirmed orders of a company that are not Completed."""
        domain = Domain([('company_id', '=', company.id), ('state', '=', 'sale')])
        field = company.sudo().lf_completed_field_id
        if field and field.name in self._fields:
            if field.ttype == 'boolean':
                domain &= Domain(field.name, '!=', True)
            elif company.sudo().lf_completed_value:
                domain &= Domain(field.name, '=', False) | Domain(
                    field.name, '!=', company.sudo().lf_completed_value)
        return domain

    # ------------------------------------------------------------------
    # Exception list (ACC-06)
    # ------------------------------------------------------------------
    @api.model
    def _lf_forecast_users(self):
        group = self.env.ref('linked_forecast.group_forecast_director')
        return group.sudo().all_user_ids

    def _compute_lf_exception(self):
        users = self._lf_forecast_users()
        for order in self:
            is_open = order.state in ('draft', 'sent') or (
                order.state == 'sale' and not order._lf_is_completed())
            order.lf_exception = bool(
                is_open and order.company_id.sudo().lf_enabled and order.user_id not in users)

    def _search_lf_exception(self, operator, value):
        if operator not in ('=', '!=') or not isinstance(value, bool):
            raise UserError(_('Unsupported search on the forecast exception.'))
        users = self._lf_forecast_users()
        companies = self.env['res.company'].sudo().search([('lf_enabled', '=', True)])
        domain = Domain.FALSE
        for company in companies:
            open_domain = Domain([('company_id', '=', company.id), ('state', 'in', ('draft', 'sent'))]) \
                | self._lf_open_domain(company)
            domain |= open_domain
        domain &= Domain('user_id', '=', False) | Domain('user_id', 'not in', users.ids)
        if (operator == '=') != value:
            domain = ~domain
        return domain

    # ------------------------------------------------------------------
    # Notes and navigation
    # ------------------------------------------------------------------
    def _lf_note(self, body, item=None, lines=None):
        """Post a readable internal note; it is never sent to the customer (ODO-03)."""
        self.ensure_one()
        user = self.env.user
        parts = [escape(body)]
        for line in lines or []:
            parts.append(escape(line))
        if item:
            footer = _('Forecast review %(cycle)s. Director: %(owner)s.',
                       cycle=item.cycle_id.name, owner=item.owner_id.name)
            if item.owner_id != user:
                footer += ' ' + _('Entered by %s on behalf of the director.', user.name)
            parts.append(escape(footer))
        self.sudo().message_post(
            body=Markup('<br/>').join(parts),
            subtype_xmlid='mail.mt_note',
            author_id=user.partner_id.id,
        )

    def action_lf_open_forecast(self):
        self.ensure_one()
        item = self.env['linked.forecast.item'].search([
            ('order_id', '=', self.id), ('cycle_id.state', '=', 'open')], limit=1)
        if not item:
            raise UserError(_('This record is not in an open forecast review.'))
        return item._lf_form_action()


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    lf_engagement_type = fields.Selection(
        ENGAGEMENT_TYPES, string='Engagement Type', compute='_compute_lf_engagement_type')

    def _compute_lf_engagement_type(self):
        for line in self:
            line.lf_engagement_type = False if line.display_type or line.is_downpayment \
                else line._lf_engagement_type()

    def _lf_engagement_type(self):
        """Engagement type from the item configuration (BR-19, Table 17, TD-01)."""
        self.ensure_one()
        product = self.product_id
        if not product or product.type != 'service':
            return 'fixed'
        return {
            'delivered_timesheet': 'tm',
            'delivered_milestones': 'milestone',
            'ordered_prepaid': 'fixed',
            'delivered_manual': 'tm',
        }.get(product.sudo().service_policy, 'fixed')
