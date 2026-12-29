from odoo import _, api, fields, models
from odoo.exceptions import UserError


class LinkedForecastEntry(models.Model):
    """Income without a sales order (FCT-10, FCT-11). It persists across cycles."""
    _name = 'linked.forecast.entry'
    _description = 'Forecast Entry without a Sales Order'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='Description', required=True)
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    owner_id = fields.Many2one('res.users', string='Director', required=True, index=True,
                               default=lambda self: self.env.user)
    partner_id = fields.Many2one('res.partner', string='Customer', required=True)
    account_id = fields.Many2one(
        'account.account', string='Income Account', required=True, check_company=True,
        domain="[('account_type', 'in', ('income', 'income_other'))]")
    lob_plan_id = fields.Many2one(related='company_id.lf_lob_plan_id')
    lob_id = fields.Many2one(
        'account.analytic.account', string='LOB', required=True,
        domain="[('plan_id', 'child_of', lob_plan_id), ('company_id', 'in', (False, company_id))]")
    currency_id = fields.Many2one('res.currency', required=True,
                                  default=lambda self: self.env.company.currency_id)
    state = fields.Selection([
        ('active', 'Active'), ('billed', 'Billed'), ('withdrawn', 'Withdrawn'), ('linked', 'Linked'),
    ], default='active', required=True, readonly=True, index=True)
    linked_order_id = fields.Many2one('sale.order', string='Linked Quote or Order', readonly=True)
    item_ids = fields.One2many('linked.forecast.item', 'entry_id', string='Forecast Items')

    @api.constrains('lob_id', 'company_id')
    def _check_lob(self):
        for entry in self:
            entry.company_id._lf_check_lob(entry.lob_id)

    @api.model_create_multi
    def create(self, vals_list):
        entries = super().create(vals_list)
        for entry in entries:
            entry._lf_check_owner()
            self.env['linked.forecast.event']._lf_log(
                'entry_created', entry, owner=entry.owner_id, new=entry.name)
        entries._lf_join_review()
        return entries

    def write(self, vals):
        if not self.env.su:
            if {'state', 'linked_order_id'} & set(vals):
                raise UserError(_('Use the actions on the forecast item to change the status of an entry.'))
            reviews = self.env['linked.forecast.review'].sudo().search([
                ('user_id', 'in', self.owner_id.ids), ('company_id', 'in', self.company_id.ids),
                ('cycle_id.state', '=', 'open')])
            reviews._lf_check_editable()
        result = super().write(vals)
        if not self.env.su:
            for entry in self:
                entry._lf_check_owner()
            self.sudo().item_ids.filtered(lambda i: i.review_id.state != 'submitted')._lf_recheck()
        return result

    def unlink(self):
        raise UserError(_('An entry cannot be deleted. Withdraw it on the forecast item instead.'))

    def _lf_check_owner(self):
        self.ensure_one()
        self.company_id._lf_check_owner_or_md(self.owner_id)

    def _lf_join_review(self):
        """Add new entries to the open review of their owner."""
        for entry in self.sudo():
            cycle = self.env['linked.forecast.cycle'].sudo().search([
                ('company_id', '=', entry.company_id.id), ('state', '=', 'open')], limit=1)
            if not cycle:
                continue
            review = cycle.review_ids.filtered(lambda r: r.user_id == entry.owner_id)
            if not review:
                review = self.env['linked.forecast.review'].sudo().create({
                    'cycle_id': cycle.id, 'user_id': entry.owner_id.id})
            if review.state == 'submitted':
                raise UserError(_(
                    'The review of %s is submitted. A Managing Director must reopen it before an entry is added.',
                    entry.owner_id.name))
            review._lf_refresh()

    def action_open_item(self):
        self.ensure_one()
        item = self.env['linked.forecast.item'].search([
            ('entry_id', '=', self.id), ('cycle_id.state', '=', 'open')], limit=1)
        if not item:
            raise UserError(_('This entry is not in an open forecast review.'))
        return item._lf_form_action()
