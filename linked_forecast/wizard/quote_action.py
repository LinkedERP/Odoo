from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_date


class LinkedForecastQuoteAction(models.TransientModel):
    """Confirm, cancel or extend a quote from the review, after a warning (QUO-04 to QUO-07)."""
    _name = 'linked.forecast.quote.action'
    _description = 'Forecast: Quote Action'

    item_id = fields.Many2one('linked.forecast.item', required=True, readonly=True)
    order_id = fields.Many2one(related='item_id.order_id')
    action = fields.Selection([('confirm', 'Confirm'), ('cancel', 'Cancel'), ('extend', 'Extend')],
                              required=True, readonly=True)
    comment = fields.Text(string='Comment or Motivation')
    new_date = fields.Date(string='New Expiry Date')
    warning = fields.Text(compute='_compute_warning')

    @api.depends('action', 'item_id')
    def _compute_warning(self):
        for wizard in self:
            order = wizard.item_id.order_id.sudo()
            name = '%s (%s)' % (order.name, order.partner_id.name)
            if wizard.action == 'confirm':
                wizard.warning = _(
                    'Quote %s will be confirmed in Odoo and become a sales order. Projects, tasks or '
                    'deliveries defined on its items are created. No confirmation email is sent to the '
                    'customer. The order then requires a forecast in this review.', name)
            elif wizard.action == 'cancel':
                wizard.warning = _(
                    'Quote %s will be cancelled in Odoo. Any forecast included for it is removed. '
                    'A comment is mandatory.', name)
            else:
                wizard.warning = _(
                    'The expiry date of quote %s will be changed in Odoo. A new future date and a '
                    'motivation are mandatory.', name)

    def action_apply(self):
        self.ensure_one()
        item = self.item_id
        item._lf_check_action()
        if item.kind != 'quote':
            raise UserError(_('This action applies to a quote.'))
        Event = self.env['linked.forecast.event']
        order_sudo = item.order_id.sudo()
        # ODO-06: lock the record and stop if it changed since it was displayed.
        order_sudo.lock_for_update()
        if str(order_sudo.write_date) != item.source_stamp or order_sudo.state not in ('draft', 'sent'):
            raise UserError(_(
                '%s was changed in Odoo since it was displayed. No update was made. '
                'Refresh the review and try again.', order_sudo.name))
        # The update itself runs with the user's own rights (Technical Design 5.1).
        order = item.order_id
        comment = (self.comment or '').strip()
        today = item.company_id._lf_today()
        if self.action == 'confirm':
            order.with_context(send_email=False).action_confirm()
            item.sudo().write({'quote_response': 'confirm', 'comment': comment or item.comment})
            Event._lf_log('quote_confirmed', order_sudo, company=item.company_id, owner=item.owner_id,
                          old='quotation', new='sales order', note=comment, cycle=item.cycle_id)
            order._lf_note(_('Quote confirmed from the forecast review.'), item=item,
                           lines=[comment] if comment else None)
        elif self.action == 'cancel':
            if not comment:
                raise UserError(_('A comment is mandatory to cancel a quote.'))
            order.action_cancel()
            item_sudo = item.sudo()
            item_sudo.amount_ids.unlink()
            if order_sudo.lf_include_in_budget:
                order_sudo.lf_include_in_budget = False
            item_sudo.write({'quote_response': 'cancel', 'comment': comment})
            Event._lf_log('quote_cancelled', order_sudo, company=item.company_id, owner=item.owner_id,
                          old='quotation', new='cancelled', note=comment, cycle=item.cycle_id)
            order._lf_note(_('Quote cancelled from the forecast review.'), item=item, lines=[comment])
        else:
            if not self.new_date or self.new_date <= today:
                raise UserError(_('The new expiry date must be later than today.'))
            if not comment:
                raise UserError(_('A motivation is mandatory to extend a quote.'))
            old = order_sudo.validity_date
            order.write({'validity_date': self.new_date})
            item.sudo().write({'quote_response': 'extend', 'comment': comment})
            Event._lf_log('quote_extended', order_sudo, company=item.company_id, owner=item.owner_id,
                          old=old, new=self.new_date, note=comment, cycle=item.cycle_id)
            order._lf_note(_(
                'Quote extended from %(old)s to %(new)s.',
                old=format_date(self.env, old) if old else _('no date'),
                new=format_date(self.env, self.new_date)), item=item, lines=[comment])
        # The order joins the correct step of the same review (QUO-05).
        item.review_id._lf_refresh()
        return {'type': 'ir.actions.act_window_close'}
