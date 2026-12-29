{
    'name': 'LinkedERP Forecasting: Financial Budget',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Forecasting',
    'summary': 'Writes each generated budget version to the Odoo Financial Budget and protects it',
    'description': """
Bridge between LinkedERP Forecasting and the Financial Budget of Odoo
Enterprise (account_reports): Technical Design 8.3 to 8.5, BUD-06, BUD-07,
BUD-10 and BUD-12.

Design check DC-11 (structure, sign and date convention of the Financial
Budget) was recorded on 29 December 2026 for Odoo 19 Enterprise. The module is
optional and is not installed automatically; installing it on staging or
production is a decision of the system owner.
""",
    'author': 'LinkedERP',
    'license': 'OPL-1',
    'depends': ['linked_forecast', 'account_reports'],
    'data': ['views/budget_views.xml'],
    'installable': True,
    'auto_install': False,
}
