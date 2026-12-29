import base64
import io
import re
from collections import defaultdict
from datetime import date, datetime

from odoo import _, fields, models
from odoo.exceptions import UserError

from ..services import patterns
from ..services.dates import month_range, month_start
from ..models.account_setup import PL_TYPES

# Column headings of the workbook layout (Data Mapping, section 3). The
# workbook is an Odoo export, so three headings carry the prefix "Items/".
HEADINGS = {
    'date': ('date', 'items/date'),
    'account': ('account', 'items/account'),
    'partner': ('partner',),
    'reference': ('reference',),
    'lob': ('lob',),
    'amount_currency': ('amount in currency',),
    'currency': ('currency',),
    'amount': ('amount', 'items/amount'),
    'company': ('company',),
    'ie': ('i/e',),
    'journal': ('journal',),
    'type': ('type',),
    'assumption': ('assumptions', 'assumption'),
}


class LinkedForecastImportPatterns(models.TransientModel):
    """One-time import of the expense patterns of the August 2026 workbook (EXP-21, 7.6)."""
    _name = 'linked.forecast.import.patterns'
    _description = 'Forecast: First Import of Expense Patterns'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    file = fields.Binary(string='Workbook (.xlsx)', required=True)
    filename = fields.Char()
    sheet_name = fields.Char(
        string='Sheet',
        help='Name of the sheet to read, for example the sheet of the August 2026 version. It may be left empty '
             'only if one sheet of the workbook has the column headings.')
    first_month = fields.Date(
        string='First Forecast Month', required=True, default=lambda self: date(2026, 8, 1),
        help='Rows before this month are ignored. From this month on, only forecast rows are read: rows '
             'marked E in the column I/E and without a journal. Rows with a journal are actuals.')
    test_run = fields.Boolean(string='Test Run', default=True,
                              help='List what would be imported and what cannot be matched, without saving.')
    result = fields.Text(readonly=True)
    already_done = fields.Boolean(related='company_id.lf_import_done')

    # ------------------------------------------------------------------
    def _read_rows(self):
        try:
            import openpyxl
            book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(self.file)), read_only=True, data_only=True)
        except Exception as error:  # noqa: BLE001
            raise UserError(_('The file cannot be read as an Excel workbook: %s', error)) from error
        wanted = (self.sheet_name or '').strip().lower()
        sheets = [sheet for sheet in book.worksheets if not wanted or sheet.title.strip().lower() == wanted]
        if not sheets:
            raise UserError(_('The workbook has no sheet named %(name)s. Sheets: %(sheets)s',
                              name=self.sheet_name, sheets=', '.join(book.sheetnames)))
        candidates = []
        for sheet in sheets:
            for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                cells = [str(c).strip().lower() if c is not None else '' for c in row]
                found = {}
                for key, names in HEADINGS.items():
                    for index, cell in enumerate(cells):
                        if cell in names and index not in found.values():
                            found[key] = index
                            break
                if {'date', 'account', 'amount'} <= set(found):
                    candidates.append((sheet, found, number))
                    break
        if not candidates:
            raise UserError(_('No sheet has the column headings Date (or Items/Date), Account and Amount.'))
        if len(candidates) > 1:
            # The workbook holds more than one version. The import runs once, so the sheet is not guessed.
            raise UserError(_(
                'More than one sheet has the column headings: %s. Enter the name of the sheet to read.',
                ', '.join(sheet.title for sheet, _columns, _number in candidates)))
        sheet, columns, heading_row = candidates[0]
        yield sheet.title, set(columns)
        for row in sheet.iter_rows(min_row=heading_row + 1, values_only=True):
            yield {key: row[index] if index < len(row) else None for key, index in columns.items()}

    @staticmethod
    def _is_forecast_expense(row, columns):
        """A forecast row of an expense: no journal, and marked E where the sheet has the column I/E."""
        if str(row.get('journal') or '').strip():
            return False
        if 'type' in columns and str(row.get('type') or '').strip().lower() not in ('', 'budget', 'forecast'):
            return False
        if 'ie' in columns:
            return str(row.get('ie') or '').strip().upper().startswith('E')
        return True

    @staticmethod
    def _to_month(value):
        if isinstance(value, datetime):
            return month_start(value.date())
        if isinstance(value, date):
            return month_start(value)
        try:
            return month_start(fields.Date.to_date(str(value)[:10]))
        except (ValueError, TypeError):
            return None

    def action_import(self):
        self.ensure_one()
        company = self.company_id
        company._lf_check_md()
        if company.lf_import_done and not self.test_run:
            raise UserError(_('The first import has already been run for %s. It can be run once.', company.name))
        env = self.env
        accounts = {a.with_company(company).code: a for a in env['account.account'].sudo().with_company(company).search(
            [('company_ids', 'in', company.id), ('account_type', 'in', PL_TYPES)])}
        Partner = env['res.partner'].sudo()
        Currency = env['res.currency'].sudo().with_context(active_test=False)
        plan = company.lf_lob_plan_id
        lobs = {a.name.strip().lower(): a for a in env['account.analytic.account'].sudo().search(
            [('plan_id', 'child_of', plan.id), ('company_id', 'in', (False, company.id))])} if plan else {}
        first = month_start(self.first_month)

        groups = defaultdict(lambda: {'months': defaultdict(float), 'lobs': defaultdict(float),
                                      'currency': None, 'reference': None, 'assumptions': []})
        unmatched = defaultdict(set)
        skipped = 0
        rows = self._read_rows()
        sheet_title, columns = next(rows)
        used_months = set()
        for row in rows:
            month = self._to_month(row.get('date'))
            if not month or month < first or not self._is_forecast_expense(row, columns):
                skipped += 1
                continue
            if row.get('company') and str(row['company']).strip().lower() != company.name.strip().lower():
                skipped += 1
                continue
            code_match = re.match(r'\s*(\d+)', str(row.get('account') or ''))
            account = accounts.get(code_match.group(1)) if code_match else None
            if not account:
                unmatched[_('Account')].add(str(row.get('account')))
                continue
            partner_name = str(row.get('partner') or '').strip()
            currency_name = str(row.get('currency') or '').strip().upper() or company.currency_id.name
            amount = row.get('amount_currency')
            if amount in (None, ''):
                amount = row.get('amount')
            try:
                amount = float(amount or 0.0)
            except (TypeError, ValueError):
                unmatched[_('Amount')].add('%s %s' % (row.get('account'), row.get('amount')))
                continue
            group = groups[(account.id, partner_name)]
            group['months'][month] += amount
            used_months.add(month)
            note = str(row.get('assumption') or '').strip()
            if note and note not in group['assumptions']:
                group['assumptions'].append(note)
            group['currency'] = group['currency'] or currency_name
            group['reference'] = group['reference'] or (str(row.get('reference') or '').strip() or None)
            lob_name = str(row.get('lob') or '').strip().lower()
            if lob_name:
                group['lobs'][lob_name] += abs(amount)

        prepared = []
        for (account_id, partner_name), group in sorted(groups.items(), key=lambda kv: kv[0]):
            partner = Partner.browse()
            if partner_name:
                partner = Partner.search([('name', '=', partner_name)], limit=2)
                if len(partner) != 1:
                    unmatched[_('Vendor')].add(partner_name)
                    continue
            currency = Currency.search([('name', '=', group['currency'])], limit=1)
            if not currency:
                unmatched[_('Currency')].add(group['currency'])
                continue
            # Every line is read over the same months: the forecast months of the sheet.
            months = month_range(min(used_months), max(used_months))
            proposal = patterns.propose_pattern({m: group['months'].get(m, 0.0) for m in months})
            lob = False
            if group['lobs']:
                lob_name = max(group['lobs'], key=lambda k: group['lobs'][k])
                lob = lobs.get(lob_name)
                if not lob:
                    unmatched[_('LOB')].add(lob_name)
            note = ' '.join(filter(None, [group['reference']] + group['assumptions']))[:500] or None
            prepared.append((account_id, partner, currency, lob, proposal, group['reference'], note))

        lines = [_('Sheet read: %s', sheet_title),
                 _('Forecast months read: %s', ', '.join(m.strftime('%b %Y') for m in sorted(used_months)) or '-'),
                 _('Rows not used (actuals, income or another company): %s', skipped),
                 _('Expense lines prepared: %s', len(prepared))]
        for label, values in sorted(unmatched.items()):
            lines.append(_('%(label)s not matched (%(count)s): %(values)s', label=label, count=len(values),
                           values='; '.join(sorted(values))))
        if not self.test_run:
            created = self._create_lines(company, prepared)
            lines.insert(0, _('Imported. Expense lines created or updated: %s. All are unconfirmed until '
                              'their owner confirms them.', created))
            company.sudo().lf_import_done = True
            env['linked.forecast.event']._lf_log(
                'first_import', company, company=company, new=self.filename, note='\n'.join(lines))
            env['linked.forecast.expense']._lf_refresh_owner_reviews(
                company, env['linked.forecast.expense'].sudo().search([('company_id', '=', company.id)]).owner_id)
        else:
            lines.insert(0, _('Test run: nothing was saved.'))
        self.result = '\n'.join(lines)
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': _('First import of expense patterns'),
        }

    def _create_lines(self, company, prepared):
        env = self.env
        Setup = env['linked.forecast.account'].sudo()
        Expense = env['linked.forecast.expense'].sudo().with_context(active_test=False)
        Override = env['linked.forecast.expense.override'].sudo()
        vendor_accounts = {account_id for account_id, partner, *_rest in prepared if partner}
        count = 0
        for account_id, partner, currency, lob, proposal, reference, note in prepared:
            setup = Setup.search([('company_id', '=', company.id), ('account_id', '=', account_id)], limit=1)
            if not setup:
                setup = Setup.with_context(lf_skip_lines=True).create({
                    'company_id': company.id, 'account_id': account_id, 'is_reviewed': False,
                    'level': 'vendor' if account_id in vendor_accounts else 'account',
                })
            elif account_id in vendor_accounts and setup.level != 'vendor':
                setup.write({'level': 'vendor'})
            description = False
            if not partner and setup.level == 'vendor':
                description = reference or _('Vendor to be confirmed')
            if partner and setup.level == 'account':
                partner = partner.browse()
            line = Expense.search([
                ('account_setup_id', '=', setup.id), ('partner_id', '=', partner.id or False),
                ('description', '=', description)], limit=1)
            values = {key: value for key, value in proposal.items() if key != 'overrides'}
            values.update(
                currency_id=currency.id, confirmed=False, imported=True, active=True,
                assumption=_('Imported from the workbook.') + (' %s' % note if note else ''))
            if lob:
                values['lob_id'] = lob.id
            if line:
                line.write(values)
            else:
                line = Expense.create(dict(values, account_setup_id=setup.id, partner_id=partner.id or False,
                                           description=description))
            line.override_ids.unlink()
            for month, amount in (proposal.get('overrides') or {}).items():
                Override.create({'expense_id': line.id, 'month': month, 'amount': amount,
                                 'reason': _('Imported from the workbook.')})
            count += 1
        return count
