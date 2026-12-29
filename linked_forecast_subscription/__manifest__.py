{
    'name': 'LinkedERP Forecasting: Subscriptions',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Forecasting',
    'summary': 'Recurring/SLA engagement type for subscription items',
    'description': """
Adds the Recurring/SLA engagement type (BR-19, Technical Design Table 17) for
order lines whose item is a recurring item of Odoo Subscriptions.

Status: written against the expected structure of Odoo Subscriptions
(Enterprise). To be verified on staging under design check DC-03 before use.
""",
    'author': 'LinkedERP',
    'license': 'OPL-1',
    'depends': ['linked_forecast', 'sale_subscription'],
    'data': [],
    'installable': True,
    'auto_install': True,
}
