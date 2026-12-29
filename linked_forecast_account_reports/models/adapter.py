"""Adapter to the Financial Budget of Odoo Enterprise (Technical Design 8.3).

Everything that depends on the structure of Enterprise is in this file. If
design check DC-11 finds other field names, another date convention or
another sign, only this file changes.
"""
from odoo import _
from odoo.exceptions import UserError

BUDGET_MODEL = 'account.report.budget'
ITEM_MODEL = 'account.report.budget.item'
BUDGET_FIELDS = {'name': 'name', 'company': 'company_id'}
ITEM_FIELDS = {'budget': 'budget_id', 'account': 'account_id', 'date': 'date', 'amount': 'amount'}
# DC-11, 29 December 2026: the model names, the field names above and the
# required company on the budget were confirmed on the staging copy. Existing
# budget items could not be read by the login used, so the sign of the amount
# and the day of the month are NOT yet confirmed.
#
# Sign of the amount of a Financial Budget item, relative to the budget lines
# of the app (income negative, expenses positive). To be confirmed by DC-11.
ITEM_SIGN = 1.0
# Key of the transaction-local marker that allows the app itself to write.
# It lives on the database cursor, so it cannot be set through the API.
WRITE_MARKER = 'linked_forecast.financial_budget_write'


def check_structure(env):
    """Stop with a clear message if Enterprise differs from the expected structure."""
    problems = []
    for model, names in ((BUDGET_MODEL, BUDGET_FIELDS), (ITEM_MODEL, ITEM_FIELDS)):
        if model not in env:
            problems.append(_('Model %s does not exist.', model))
            continue
        for name in names.values():
            if name not in env[model]._fields:
                problems.append(_('Field %(field)s does not exist on %(model)s.', field=name, model=model))
    if problems:
        raise UserError(_(
            'The Financial Budget of this Odoo version differs from the structure the Forecasting app '
            'expects. Nothing was created.') + '\n' + '\n'.join(problems))


def budget_values(budget):
    return {BUDGET_FIELDS['name']: budget.name, BUDGET_FIELDS['company']: budget.company_id.id}


def item_values(financial_budget, item):
    """Values of one Financial Budget item from ``{'account_id', 'date', 'amount'}``."""
    return {
        ITEM_FIELDS['budget']: financial_budget.id,
        ITEM_FIELDS['account']: item['account_id'],
        ITEM_FIELDS['date']: item['date'],
        ITEM_FIELDS['amount']: ITEM_SIGN * item['amount'],
    }


def read_items(env, financial_budget):
    """Items read back from Odoo as ``{(account_id, month): amount}`` in the sign of the budget lines."""
    totals = {}
    Item = env[ITEM_MODEL].sudo()
    for item in Item.search([(ITEM_FIELDS['budget'], '=', financial_budget.id)]):
        key = (item[ITEM_FIELDS['account']].id, item[ITEM_FIELDS['date']].replace(day=1))
        totals[key] = totals.get(key, 0.0) + ITEM_SIGN * item[ITEM_FIELDS['amount']]
    return totals
