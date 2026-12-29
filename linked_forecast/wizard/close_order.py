from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services.dates import month_label


class LinkedForecastCloseOrder(models.TransientModel):
    """Close an order by setting the Completed field, after a warning (ORD-04, ORD-05, BR-10)."""
    _name = 'linked.forecast.close.order'
    _description = 'Forecast: Close Order'

    item_id = fields.Many2one('linked.forecast.item', required=True, readonly=True)
    order_id = fields.Many2one(related='item_id.order_id')
    company_id = fields.Many2one(related='item_id.company_id')
    reason_id = fields.Many2one('linked.forecast.reason', required=True, domain=[('usage', '=', 'close')])
    comment = fields.Text()
    replacement_order_id = fields.Many2one(
        'sale.order', string='Replacement Order',
        domain="[('company_id', '=', company_id), ('state', '=', 'sale'), ('id', '!=', order_id)]")
    later_total = fields.Float(compute='_compute_later', digits=(16, 2))
    later_text = fields.Char(compute='_compute_later')
    remove_later = fields.Boolean(string='Remove the forecast amounts after the current month')
    warning = fields.Text(compute='_compute_warning')

    @api.depends('item_id')
    def _compute_later(self):
        for wizard in self:
            item = wizard.item_id.sudo()
            later = item.amount_ids.filtered(lambda a: a.month > item.review_id.month and a.amount)
            wizard.later_total = sum(later.mapped('amount'))
            wizard.later_text = ', '.join(
                '%s %s' % (month_label(a.month), item.currency_id.format(a.amount)) for a in later) or False

    @api.depends('item_id')
    def _compute_warning(self):
        for wizard in self:
            order = wizard.item_id.order_id.sudo()
            wizard.warning = _(
                'Order %(name)s (%(partner)s) will be marked Completed in Odoo. It leaves the review, '
                'unless an amount invoiced this month still has to be forecast. Forecast amounts after '
                'the current month must be removed first.',
                name=order.name, partner=order.partner_id.name)

    def action_apply(self):
        self.ensure_one()
        item = self.item_id
        item._lf_check_action()
        if item.kind != 'order':
            raise UserError(_('Only a confirmed sales order can be closed.'))
        if self.replacement_order_id and self.replacement_order_id == item.order_id:
            raise UserError(_('The replacement order must be another order.'))
        item_sudo = item.sudo()
        order = item_sudo.order_id
        # ODO-06: lock the record and stop if it changed since it was displayed.
        order.lock_for_update()
        if str(order.write_date) != item.source_stamp:
            raise UserError(_(
                '%s was changed in Odoo since it was displayed. No update was made. '
                'Refresh the review and try again.', order.name))
        if order._lf_is_completed():
            raise UserError(_('%s is already Completed.', order.name))
        later = item_sudo.amount_ids.filtered(lambda a: a.month > item_sudo.review_id.month)
        if later.filtered('amount') and not self.remove_later:
            raise UserError(_(
                'This order has forecast amounts after the current month (%s). '
                'Tick the box to remove them before closing (BR-10).', self.later_text))
        # The milestone rows of later months go with the amounts.
        later.unlink()
        # Elevated rights: the director may lack rights on the Completed field (5.1).
        order._lf_set_completed()
        values = {
            'order_response': 'close', 'reason_id': self.reason_id.id,
            'comment': (self.comment or '').strip() or item_sudo.comment,
            'replacement_order_id': self.replacement_order_id.id,
        }
        if item_sudo.is_overbilled:
            values['overbilled_response'] = 'close'
        item_sudo.write(values)
        replacement = self.replacement_order_id.sudo().name
        self.env['linked.forecast.event']._lf_log(
            'order_closed', order, company=item.company_id, owner=item.owner_id, old='open',
            new='completed', cycle=item.cycle_id,
            note='; '.join(filter(None, [
                self.reason_id.name, (self.comment or '').strip(),
                _('Replaced by %s', replacement) if replacement else ''])))
        lines = [_('Reason: %s', self.reason_id.name)]
        if self.comment:
            lines.append(self.comment)
        if replacement:
            lines.append(_('Replacement order: %s', replacement))
        order._lf_note(_('Order closed (Completed) from the forecast review.'), item=item, lines=lines)
        item.review_id._lf_refresh()
        return {'type': 'ir.actions.act_window_close'}
