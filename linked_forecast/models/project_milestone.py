from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_date


class ProjectMilestone(models.Model):
    _inherit = 'project.milestone'

    def _lf_set_deadline(self, new_date, shown_date, item):
        """Update the milestone date from a forecast item (FCT-13).

        Runs with elevated rights after the ownership check, because a director
        may lack project rights (Technical Design 5.1).
        """
        self.ensure_one()
        item.company_id._lf_check_owner_or_md(item.owner_id)
        milestone = self.sudo()
        milestone.lock_for_update()
        if milestone.deadline != shown_date:
            raise UserError(_(
                'Milestone "%s" was changed in Odoo since it was displayed. '
                'Refresh the item and try again.', milestone.name))
        old = milestone.deadline
        if old == new_date:
            return
        milestone.deadline = new_date
        env = self.env
        env['linked.forecast.event']._lf_log(
            'milestone_date', milestone, company=item.company_id, owner=item.owner_id,
            old=old, new=new_date, cycle=item.cycle_id,
            note=item.order_id.name)
        item.order_id._lf_note(_(
            'Milestone "%(name)s": date changed from %(old)s to %(new)s.',
            name=milestone.name,
            old=format_date(env, old) if old else _('no date'),
            new=format_date(env, new_date)), item=item)
