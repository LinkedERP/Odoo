{
    'name': 'LinkedERP Forecasting: Financial Budget',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Forecasting',
    'summary': 'Writes each generated budget version to the Odoo Financial Budget and protects it',
    'description': """
Bridge between LinkedERP Forecasting and the Financial Budget of Odoo
Enterprise (account_reports): Technical Design 8.3 to 8.5, BUD-06, BUD-07,
BUD-10 and BUD-12.

Status: DRAFT. Written against the expected structure of the Financial Budget
(a budget with a name and company; items with an account, date and amount).
The Technical Design requires design check DC-11 (structure, sign and date
convention, verified on staging) before build step 7. Do not install on
production before that check is recorded. It is therefore not installed
automatically.
""",
    'author': 'LinkedERP',
    'license': 'OPL-1',
    'depends': ['linked_forecast', 'account_reports'],
    'data': ['views/budget_views.xml'],
    'installable': True,
    'auto_install': False,
}
