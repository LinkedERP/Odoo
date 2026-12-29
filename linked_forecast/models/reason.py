from odoo import fields, models


class LinkedForecastReason(models.Model):
    _name = 'linked.forecast.reason'
    _description = 'Forecast Reason'
    _order = 'usage, sequence, id'

    name = fields.Char(required=True, translate=True)
    usage = fields.Selection([
        ('nil', 'Nil forecast'),
        ('shortfall', 'Forecast below remaining value'),
        ('close', 'Close order'),
    ], required=True, default='nil')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
