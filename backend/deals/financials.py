"""Financial intake, deterministic reconciliation (FIN-05), add-backs (FIN-03), the financial review (FIN-04)
and the CIM readiness gate (FIN-06).

All arithmetic is plain code: no AI is involved in deciding whether numbers reconcile. Figures are read from an
uploaded spreadsheet or text PDF by plain code; only when a PDF has text but no recognisable table may the AI read it,
and its reading is used only if every amount appears on the page it cites. Extracted figures are never verified.

Rules taken from the client prototype (G1.6.2):
* a blank figure is unknown, never $0; zero and negative values are kept as entered;
* EBITDA / SDE are calculated only when every component is entered
  (EBITDA = net income + interest + taxes + D&A + EBITDA add-backs; SDE = EBITDA + owner compensation + SDE add-backs);
* a reported figure that differs from the calculation by more than max($1,000, 1%) is a material conflict and
  stays open until a resolution note is recorded;
* saving never approves: a broker or admin approves the current version explicitly, and the approval is bound
  to a fingerprint of that version so later changes make it stale.
"""
import csv
import hashlib
import json
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from .models import FinancialLine, FinancialReview

# client field -> stored metric. The first four are the reported figures; the rest are optional components.
REPORTED = {'revenue': 'revenue', 'grossProfit': 'gross_profit', 'sde': 'sde', 'ebitda': 'ebitda'}
COMPONENTS = {'cogs': 'cogs', 'netIncome': 'net_income', 'ownerComp': 'owner_comp', 'interest': 'interest', 'taxes': 'taxes',
              'da': 'da'}
# The detail of a period (D91), all optional: what the business spends to run, and what is tied up in it at the period's end.
EXPENSES = {'payroll': 'payroll', 'marketing': 'marketing', 'fulfillment': 'fulfillment', 'occupancy': 'occupancy', 'otherOpex': 'other_opex'}
BALANCES = {'receivables': 'receivables', 'inventory': 'inventory', 'payables': 'payables'}
METRICS = {**REPORTED, **COMPONENTS, **EXPENSES, **BALANCES}
LABELS = {'revenue': 'revenue', 'cogs': 'cost of goods sold', 'grossProfit': 'gross profit', 'sde': 'SDE', 'ebitda': 'EBITDA', 'netIncome': 'net income',
          'ownerComp': 'owner compensation', 'interest': 'interest', 'taxes': 'taxes', 'da': 'depreciation & amortization',
          'payroll': 'payroll', 'marketing': 'marketing', 'fulfillment': 'fulfillment and shipping', 'occupancy': 'rent and occupancy', 'otherOpex': 'other operating costs',
          'receivables': 'accounts receivable', 'inventory': 'inventory', 'payables': 'accounts payable'}
ADDBACK_METRIC = 'addback'
HEADER_ALIASES = {
    'revenue': ('revenue', 'sales', 'total revenue', 'net sales', 'gross sales', 'total sales'),
    'grossProfit': ('gross profit', 'gross margin $', 'gp'),
    'sde': ('sde', "seller's discretionary earnings", 'sellers discretionary earnings', 'owner earnings'),
    'ebitda': ('ebitda', 'adjusted ebitda'),
    'netIncome': ('net income', 'net profit'),
    'cogs': ('cogs', 'cost of goods sold', 'cost of sales', 'cost of revenue'),
    'payroll': ('payroll', 'wages', 'salaries', 'salaries and wages', 'payroll and benefits'),
    'marketing': ('marketing', 'advertising', 'marketing and advertising', 'sales and marketing'),
    'fulfillment': ('fulfillment', 'shipping', 'fulfillment and shipping', 'freight out'),
    'occupancy': ('rent', 'occupancy', 'rent and occupancy', 'rent and utilities'),
    'otherOpex': ('other operating costs', 'other operating expenses', 'general and administrative', 'g&a'),
    'interest': ('interest', 'interest expense'), 'taxes': ('taxes', 'income taxes'), 'da': ('depreciation and amortization', 'depreciation & amortization', 'd&a'),
    'ownerComp': ('owner compensation', "owner's compensation", 'officer compensation'),
    'receivables': ('accounts receivable', 'receivables'), 'inventory': ('inventory', 'inventories'), 'payables': ('accounts payable', 'payables'),
}
MIN_YEAR, MAX_YEAR = 1990, 2100
CONFLICT_ABS, CONFLICT_PCT = Decimal('1000'), Decimal('0.01')
MIN_YEARS = 3
CURRENCIES = ('USD', 'CAD', 'EUR', 'GBP', 'AUD', 'MXN')


class FinancialError(ValueError):
    pass


TTM = 'TTM'


def parse_period(value):
    """A reporting period: a fiscal year (int) or 'TTM' (the trailing twelve months, FIN-01)."""
    text = str(value if value is not None else '').strip()
    if text.upper() in (TTM, 'LTM'):
        return TTM
    if not text:
        raise FinancialError('Choose the fiscal year of each period')
    try:
        year = int(text)
    except ValueError:
        raise FinancialError(f'"{text}" is not a fiscal year or TTM')
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise FinancialError(f'Year {year} is out of range')
    return year


def period_key(period):
    """Sort order: fiscal years oldest first, then the TTM (the most recent period)."""
    return (1, 0) if period == TTM else (0, int(period))


def ttm_dates(value):
    """'2026-09' -> (2025-10-01, 2026-09-30): the twelve months ending in that month."""
    match = re.fullmatch(r'((?:19|20)\d{2})-(0[1-9]|1[0-2])', str(value or '').strip()[:7])
    if not match:
        raise FinancialError('TTM: choose the month the trailing twelve months end')
    year, month = int(match.group(1)), int(match.group(2))
    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    start = date(year - (month < 12), month % 12 + 1, 1)
    return start, end


def period_dates(period, ttm_end=None):
    if period == TTM:
        return ttm_dates(ttm_end)
    return date(period, 1, 1), date(period, 12, 31)


def period_name(row):
    """Human label: '2025' or 'TTM (ending Sep 2026)'."""
    if row.get('year') == TTM and row.get('ttmEnd'):
        end = date(int(row['ttmEnd'][:4]), int(row['ttmEnd'][5:7]), 1)
        return f"TTM (ending {end:%b %Y})"
    return str(row.get('year'))


def to_amount(value, label):
    """'' / None -> None (unknown). '(5,000)' -> -5000. Anything else must be a number."""
    if value is None or str(value).strip() == '':
        return None
    text = str(value).replace(',', '').replace('$', '').strip()
    negative = text.startswith('(') and text.endswith(')')
    text = text.strip('()')
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise FinancialError(f'{label}: "{value}" is not a number')
    if not number.is_finite():
        raise FinancialError(f'{label}: "{value}" is not a number')
    return -number if negative else number


def is_material_conflict(a, b):
    if a is None or b is None:
        return False
    return abs(a - b) > max(CONFLICT_ABS, CONFLICT_PCT * max(abs(a), abs(b)))


def clean_rows(rows, files=None):
    """files: {id: StoredFile} of the deal's financial documents, for the per-year source document."""
    if not isinstance(rows, list):
        raise FinancialError('financials must be a list')
    cleaned = []
    for row in rows:
        if not isinstance(row, dict):
            raise FinancialError('Each financial row must be an object')
        year = parse_period(row.get('year'))
        ttm_end = None
        if year == TTM:
            if any(r['year'] == TTM for r in cleaned):
                raise FinancialError('Only one TTM period can be entered')
            ttm_end = ttm_dates(row.get('ttmEnd'))[1].strftime('%Y-%m')
        source_id = str(row.get('sourceFileId') or '')
        if source_id and files is not None and source_id not in files:
            raise FinancialError(f'{year}: choose one of the uploaded financial documents as the source')
        cleaned.append({
            'year': year, 'ttmEnd': ttm_end,
            **{key: to_amount(row.get(key), f'{year} {LABELS[key]}') for key in METRICS},
            'sourceNote': str(row.get('sourceNote') or '').strip()[:255],
            'brokerVerified': bool(row.get('brokerVerified')),
            'sourceFile': files.get(source_id) if (files and source_id) else None,
        })
    return cleaned


def clean_addbacks(deal, raw, years):
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise FinancialError('addbacks must be a list')
    files = {str(f.id): f for f in deal.files.filter(deleted_at__isnull=True, storage_key__isnull=False)}
    cleaned = []
    for item in raw:
        if not isinstance(item, dict):
            raise FinancialError('Each add-back must be an object')
        description = str(item.get('description') or '').strip()[:255]
        if not description:
            raise FinancialError('Each add-back needs a description')
        try:
            period = parse_period(item.get('period'))
        except FinancialError:
            raise FinancialError(f'Add-back "{description}": choose the period it applies to')
        if period not in years:
            raise FinancialError(f'Add-back "{description}": {period} is not one of the entered periods')
        amount = to_amount(item.get('amount'), f'Add-back "{description}"')
        if amount is None:
            raise FinancialError(f'Add-back "{description}": enter the amount')
        applies = str(item.get('appliesTo') or 'sde').lower()
        if applies not in FinancialLine.AppliesTo.values:
            raise FinancialError(f'Add-back "{description}": appliesTo must be sde, ebitda or both')
        evidence = files.get(str(item.get('evidenceFileId') or ''))
        if evidence is None:
            raise FinancialError(f'Add-back "{description}": choose the uploaded document that supports it')
        cleaned.append({'period': period, 'description': description, 'amount': amount, 'appliesTo': applies,
                        'evidence': evidence, 'accepted': bool(item.get('accepted'))})
    return cleaned


def clean_settings(data, previous):
    """Currency / FX and the newer-business exception. Keys that are absent keep the previous version's values."""
    def pick(key, attr):
        return data[key] if key in data else (getattr(previous, attr) if previous else None)

    currency = str(pick('currency', 'currency') or 'USD').upper()
    if currency not in CURRENCIES:
        raise FinancialError(f'currency must be one of {", ".join(CURRENCIES)}')
    settings = {'currency': currency, 'fx_rate': None, 'fx_as_of': None, 'fx_source': None}
    if currency != 'USD':
        rate = to_amount(pick('fxRate', 'fx_rate'), 'FX rate')
        as_of = pick('fxAsOf', 'fx_as_of')
        source = str(pick('fxSource', 'fx_source') or '').strip()[:200]
        if rate is None or rate <= 0:
            raise FinancialError(f'Enter the {currency} to USD exchange rate (USD per 1 {currency})')
        try:
            as_of = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of or ''))
        except ValueError:
            raise FinancialError('Enter the date the exchange rate applies to')
        if not source:
            raise FinancialError('Enter where the exchange rate comes from')
        settings.update(fx_rate=rate, fx_as_of=as_of, fx_source=source)
    newer = pick('newerBusiness', 'newer_business')
    note = str(pick('newerBusinessNote', 'newer_business_note') or '').strip()
    settings.update(newer_business=bool(newer), newer_business_note=note[:2000] or None)
    return settings


def current_review(deal):
    return deal.financial_reviews.exclude(status=FinancialReview.Status.SUPERSEDED).order_by('-version').first()


def last_approved_review(deal):
    return deal.financial_reviews.filter(approved_at__isnull=False).order_by('-version').first()


# ---- calculation -------------------------------------------------------------------------------

def operating_costs(row):
    """The period's operating costs when every line of them is entered, else None (a missing line is never taken as zero)."""
    values = [row.get(k) for k in EXPENSES]
    return sum(values, Decimal('0')) if all(v is not None for v in values) else None


def operating_ebitda(row):
    """EBITDA from the top down: gross profit less the operating costs (which leave out interest, taxes and depreciation)."""
    costs = operating_costs(row)
    return row['grossProfit'] - costs if costs is not None and row.get('grossProfit') is not None else None


def compute_period(row, addbacks):
    """Calculated EBITDA / SDE for one year (None while a component is missing) and any material conflicts."""
    accepted = [a for a in addbacks if a['period'] == row['year'] and a['accepted']]
    adj_ebitda = sum((a['amount'] for a in accepted if a['appliesTo'] in ('ebitda', 'both')), Decimal('0'))
    adj_sde = sum((a['amount'] for a in accepted if a['appliesTo'] == 'sde'), Decimal('0'))
    ebitda = sde = None
    parts = [row.get(k) for k in ('netIncome', 'interest', 'taxes', 'da')]
    if all(p is not None for p in parts):
        ebitda = sum(parts, Decimal('0')) + adj_ebitda
        if row.get('ownerComp') is not None:
            sde = ebitda + row['ownerComp'] + adj_sde
    conflicts = []
    for key, calculated in (('ebitda', ebitda), ('sde', sde)):
        if is_material_conflict(row.get(key), calculated):
            conflicts.append({'year': row['year'], 'metric': key, 'reported': row[key], 'calculated': calculated})
    adjusted_sde = sde if sde is not None else (
        row['sde'] + adj_ebitda + adj_sde if row.get('sde') is not None else None)
    adjusted_ebitda = ebitda if ebitda is not None else (
        row['ebitda'] + adj_ebitda if row.get('ebitda') is not None else None)
    return {'year': row['year'], 'calculatedEbitda': ebitda, 'calculatedSde': sde, 'adjustedSde': adjusted_sde,
            'adjustedEbitda': adjusted_ebitda, 'addbacks': adj_ebitda + adj_sde, 'conflicts': conflicts}


# A removed prototype button saved fictional figures with this source note; they block approval wherever they remain.
SAMPLE_NOTE = 'Sample extraction'


def reconcile(rows):
    """Row-level blocking reasons; empty means the figures themselves are usable."""
    reasons = []
    if not rows:
        return ['Add at least one year of financial results.']
    years = [r['year'] for r in rows]
    for year in sorted({y for y in years if years.count(y) > 1}, key=period_key):
        reasons.append(f'{year} is entered more than once.')
    for r in sorted(rows, key=lambda x: period_key(x['year'])):
        y, revenue = r['year'], r.get('revenue')
        if revenue is None:
            reasons.append(f'{y}: enter revenue.')
        elif revenue <= 0:
            reasons.append(f'{y}: revenue must be greater than zero.')
        gp, sde, ebitda = r.get('grossProfit'), r.get('sde'), r.get('ebitda')
        if revenue is not None and gp is not None and gp > revenue:
            reasons.append(f'{y}: gross profit is higher than revenue.')
        cogs = r.get('cogs')
        if revenue is not None and cogs is not None and gp is not None and is_material_conflict(revenue - cogs, gp):
            reasons.append(f'{y}: revenue minus COGS (${revenue - cogs:,.0f}) does not match gross profit (${gp:,.0f}).')
        top_down, bottom_up = operating_ebitda(r), compute_period(r, [])['calculatedEbitda']
        bottom_up = bottom_up if bottom_up is not None else ebitda
        if top_down is not None and bottom_up is not None and is_material_conflict(top_down, bottom_up):
            reasons.append(f'{y}: gross profit less operating costs (${top_down:,.0f}) does not match EBITDA (${bottom_up:,.0f}). Check the operating costs; interest, taxes and depreciation do not belong in them.')
        for key in (*EXPENSES, *BALANCES):
            if r.get(key) is not None and r[key] < 0:
                reasons.append(f'{y}: {LABELS[key]} cannot be negative.')
        if revenue is not None and sde is not None and sde > revenue:
            reasons.append(f'{y}: SDE is higher than revenue.')
        if revenue is not None and ebitda is not None and ebitda > revenue:
            reasons.append(f'{y}: EBITDA is higher than revenue.')
        if sde is not None and ebitda is not None and ebitda > sde and sde != 0:
            reasons.append(f'{y}: EBITDA is higher than SDE (SDE adds back owner compensation, so it is normally higher).')
        if sde is None and ebitda is None and compute_period(r, [])['calculatedSde'] is None:
            reasons.append(f'{y}: enter SDE / EBITDA.')
        if not r['brokerVerified']:
            reasons.append(f'{y}: the broker has not verified these figures against the source statements.')
        if str(r.get('sourceNote') or '').startswith(SAMPLE_NOTE):
            reasons.append(f'{y}: these are sample (fictional) figures; enter the figures from the statements.')
    return reasons


def fingerprint(review):
    """SHA-256 of everything an approval vouches for. Any change produces a different value."""
    lines = sorted(
        [l.line_type, l.period_label, l.metric, str(l.amount), l.applies_to or '', l.is_accepted,
         str(l.source_file_id or ''), (l.resolution_note or '').strip()]
        for l in review.lines.all())
    data = {'v': review.version, 'currency': review.currency, 'fx': [str(review.fx_rate or ''), str(review.fx_as_of or ''),
            review.fx_source or ''], 'newer': [review.newer_business, review.newer_business_note or ''], 'lines': lines}
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


# ---- storage -----------------------------------------------------------------------------------

@transaction.atomic
def save_rows(deal, rows, user=None, source_file=None, extra=None):
    """Store a new draft version (older ones are superseded) and evaluate it. Returns (review, reasons).

    `extra` may carry addbacks, currency / FX and the newer-business exception; when a key is absent the
    previous version's value is kept, so a spreadsheet import does not drop the add-back schedule.
    """
    extra = extra or {}
    files = {str(f.id): f for f in deal.files.filter(category='financial', deleted_at__isnull=True, storage_key__isnull=False)}
    rows = clean_rows(rows, files)
    previous = deal.financial_reviews.select_for_update().order_by('-version')
    last = previous.first()
    settings = clean_settings(extra, last)
    years = {r['year'] for r in rows}
    ttm_end = next((r['ttmEnd'] for r in rows if r['year'] == TTM), None)
    if 'addbacks' in extra:
        addbacks = clean_addbacks(deal, extra.get('addbacks'), years)
    else:
        addbacks = [a for a in review_addbacks(last, objects=True) if a['period'] in years] if last else []
    old_resolutions = {(l.period_label, l.metric, str(l.amount), l.source_ref): l for l in
                       (last.lines.filter(is_material_conflict=True, resolved_at__isnull=False).select_related('resolved_by') if last else [])}
    # An unapproved draft is rewritten in place, so autosave does not raise the version number. A new version
    # starts only after an approval (approvals and the CIMs built on them always point at an unchanged version).
    if last is not None and not last.approved_at and not last.cim_versions.exists():
        review = last
        for attr, value in settings.items():
            setattr(review, attr, value)
        review.status = FinancialReview.Status.DRAFT
        review.save()
        review.lines.all().delete()
    else:
        previous.exclude(status=FinancialReview.Status.SUPERSEDED).update(status=FinancialReview.Status.SUPERSEDED)
        review = FinancialReview.objects.create(deal=deal, version=(last.version + 1) if last else 1,
                                                status=FinancialReview.Status.DRAFT, **settings)
    for r in rows:
        calc = compute_period(r, addbacks)
        conflicts = {c['metric']: c for c in calc['conflicts']}
        for key, metric in METRICS.items():
            if r[key] is None:
                continue
            conflict = conflicts.get(key)
            ref = f"calc:{conflict['calculated'].quantize(Decimal('0.01'))}" if conflict else None
            kept = old_resolutions.get((str(r['year']), metric, str(r[key].quantize(Decimal('0.01'))), ref)) if conflict else None
            start, end = period_dates(r['year'], r['ttmEnd'])
            FinancialLine.objects.create(
                review=review, line_type=FinancialLine.LineType.REPORTED, period_label=str(r['year']),
                period_kind=FinancialLine.PeriodKind.TTM if r['year'] == TTM else FinancialLine.PeriodKind.FISCAL_YEAR,
                start_date=start, end_date=end, metric=metric, amount=r[key], description=r['sourceNote'] or None,
                source_file=r.get('sourceFile') or source_file, is_accepted=r['brokerVerified'],
                is_material_conflict=bool(conflict), source_ref=ref,
                resolution_note=kept.resolution_note if kept else None,
                resolved_by=kept.resolved_by if kept else None, resolved_at=kept.resolved_at if kept else None,
            )
    for a in addbacks:
        start, end = period_dates(a['period'], ttm_end)
        FinancialLine.objects.create(
            review=review, line_type=FinancialLine.LineType.ADJUSTMENT, period_label=str(a['period']),
            period_kind=FinancialLine.PeriodKind.TTM if a['period'] == TTM else FinancialLine.PeriodKind.FISCAL_YEAR,
            start_date=start, end_date=end, metric=ADDBACK_METRIC, amount=a['amount'], description=a['description'],
            applies_to=a['appliesTo'], source_file=a['evidence'], is_accepted=a['accepted'],
        )
    status = review_status(deal, review)
    review.status = FinancialReview.Status.DRAFT if status['state'] == 'ready' else FinancialReview.Status.NEEDS_RESOLUTION
    review.save(update_fields=['status', 'updated_at'])
    return review, status['reasons']


@transaction.atomic
def resolve_conflict(deal, line_id, note, user):
    review = current_review(deal)
    if review is None:
        raise FinancialError('There are no financials to resolve')
    if review.approved_at:
        raise FinancialError('This version is already approved; save a new version to change it')
    line = review.lines.filter(id=line_id, is_material_conflict=True).first()
    if line is None:
        raise FinancialError('That conflict is not part of the current financial version')
    note = str(note or '').strip()
    if len(note) < 5:
        raise FinancialError('Explain how the conflict was resolved (which figure is correct and why)')
    line.resolution_note, line.resolved_by, line.resolved_at = note[:2000], user, timezone.now()
    line.save()
    status = review_status(deal, review)
    review.status = FinancialReview.Status.DRAFT if status['state'] == 'ready' else FinancialReview.Status.NEEDS_RESOLUTION
    review.save(update_fields=['status', 'updated_at'])
    return line


@transaction.atomic
def approve(deal, user, acknowledge_newer=False):
    review = current_review(deal)
    if review is None:
        raise FinancialError('Enter the financials before approving them')
    status = review_status(deal, review)
    if status['state'] == 'approved':
        raise FinancialError(f'Financial version {review.version} is already approved')
    if status['state'] != 'ready':
        raise FinancialError('Not ready for approval: ' + ' '.join(status['reasons']))
    years = review.lines.filter(line_type=FinancialLine.LineType.REPORTED).values('period_label').distinct().count()
    if review.newer_business and years < MIN_YEARS and not acknowledge_newer:
        # Prototype: approving a newer business with fewer than three years is an explicit acknowledgement.
        raise FinancialError(f'Only {years} year(s) of results. Confirm that you approve this as a newer business: '
                             f'{review.newer_business_note or ""}')
    review.status = FinancialReview.Status.APPROVED
    review.approved_by, review.approved_at = user, timezone.now()
    review.approved_hash = fingerprint(review)
    review.save()
    return review


def reopen_for_review(deal, user=None):
    """A relaunch changed the financial figures: copy the approved version into a new, unapproved version.

    The figures, add-backs, settings and conflict resolutions carry over; the broker edits them and approves
    again. Nothing happens when the current version is not approved (it already needs a review).
    """
    review = current_review(deal)
    if review is None or not review.approved_at:
        return review
    new, _ = save_rows(deal, review_rows(review), user)
    return new


# ---- reading -----------------------------------------------------------------------------------

def _num(value):
    return float(value) if value is not None else None


def review_rows(review):
    if review is None:
        return []
    by_year = {}
    for line in review.lines.filter(line_type=FinancialLine.LineType.REPORTED).select_related('source_file').order_by('period_label'):
        key = next((k for k, m in METRICS.items() if m == line.metric), None)
        if key is None:
            continue
        period = parse_period(line.period_label)
        row = by_year.setdefault(line.period_label, {
            '_id': line.period_label, 'year': period,
            'ttmEnd': line.end_date.strftime('%Y-%m') if period == TTM and line.end_date else None,
            'sourceNote': line.description or '',
            'brokerVerified': True, 'sourceFileId': None, 'sourceFileName': None, **{k: None for k in METRICS},
        })
        row[key] = float(line.amount)
        row['brokerVerified'] = row['brokerVerified'] and line.is_accepted
        if line.source_file_id and not row['sourceFileId']:
            row['sourceFileId'], row['sourceFileName'] = str(line.source_file_id), line.source_file.original_name if line.source_file else None
    return sorted(by_year.values(), key=lambda r: period_key(r['year']))


def review_addbacks(review, objects=False):
    if review is None:
        return []
    items = []
    for line in review.lines.filter(line_type=FinancialLine.LineType.ADJUSTMENT).select_related('source_file').order_by('period_label', 'created_at'):
        if objects:
            items.append({'period': parse_period(line.period_label), 'description': line.description or '', 'amount': line.amount,
                          'appliesTo': line.applies_to, 'evidence': line.source_file, 'accepted': line.is_accepted})
        else:
            items.append({'_id': str(line.id), 'period': parse_period(line.period_label), 'description': line.description or '',
                          'amount': float(line.amount), 'appliesTo': line.applies_to,
                          'evidenceFileId': str(line.source_file_id) if line.source_file_id else None,
                          'evidenceName': str(line.source_file) if line.source_file else None, 'accepted': line.is_accepted})
    return items


def _rows_for_calc(review):
    return [{**{k: (Decimal(str(v)) if isinstance(v, float) else v) for k, v in r.items()}} for r in review_rows(review)]


def review_status(deal, review=None):
    """The prototype's version-specific review state plus every reason that blocks approval."""
    review = review if review is not None else current_review(deal)
    if review is None:
        return {'state': 'missing', 'label': 'Not started', 'reasons': ['Add at least one year of financial results.'],
                'conflicts': [], 'periods': []}
    rows = _rows_for_calc(review)
    addbacks = review_addbacks(review, objects=True)
    periods = [compute_period(r, addbacks) for r in rows]
    reasons = reconcile(rows)
    conflict_lines = list(review.lines.filter(is_material_conflict=True).order_by('period_label', 'metric'))
    calc_by_key = {(str(c['year']), REPORTED[c['metric']]): c for p in periods for c in p['conflicts']}
    conflicts = []
    for line in conflict_lines:
        calc = calc_by_key.get((line.period_label, line.metric))
        label = 'SDE' if line.metric == 'sde' else 'EBITDA'
        conflicts.append({'_id': str(line.id), 'year': parse_period(line.period_label), 'metric': label,
                          'reported': float(line.amount),
                          'calculated': _num(calc['calculated']) if calc else _num(Decimal((line.source_ref or 'calc:0')[5:])),
                          'resolved': bool(line.resolved_at), 'note': line.resolution_note or ''})
    open_conflicts = [c for c in conflicts if not c['resolved']]
    for c in open_conflicts:
        reasons.append(f"{c['year']}: reported {c['metric']} ${c['reported']:,.0f} differs from the calculated "
                       f"${c['calculated']:,.0f}. Record which figure is correct.")
    if review.currency != 'USD' and not (review.fx_rate and review.fx_as_of and review.fx_source):
        reasons.append(f'Enter the {review.currency} exchange rate, its date and its source.')
    if len({r['year'] for r in rows}) < MIN_YEARS:
        if not review.newer_business:
            reasons.append(f'Fewer than {MIN_YEARS} periods entered: add years or the TTM, or mark this as a newer business.')
        elif not (review.newer_business_note or '').strip():
            reasons.append('Newer business: acknowledge why fewer than three years of results are available.')
    documents = deal.files.filter(category='financial', deleted_at__isnull=True, storage_key__isnull=False).exists()
    if not documents:
        reasons.insert(0, 'Upload the financial statements the figures come from.')
    if review.approved_at and review.approved_hash == fingerprint(review):
        state, label = 'approved', 'Approved'
    elif not documents:
        state, label = 'documents_missing', 'Documents Missing'
    elif open_conflicts:
        state, label = 'discrepancies', 'Discrepancies Found'
    elif reasons:
        state, label = 'needs_review', 'Needs Review'
    else:
        state, label = 'ready', 'Ready for Approval'
    return {'state': state, 'label': label, 'reasons': [] if state == 'approved' else reasons, 'conflicts': conflicts,
            'periods': [{**p, 'conflicts': len(p['conflicts']), **{k: _num(p[k]) for k in
                         ('calculatedEbitda', 'calculatedSde', 'adjustedSde', 'adjustedEbitda', 'addbacks')}} for p in periods]}


def financial_status(deal):
    review = current_review(deal)
    status = review_status(deal, review)
    approved = last_approved_review(deal)
    stale_from = approved.version if approved and review and approved.id != review.id else None
    return {'ready': status['state'] == 'approved', 'status': status['state'], 'label': status['label'],
            'version': review.version if review else 0, 'reasons': status['reasons'], 'conflicts': status['conflicts'],
            'periods': status['periods'], 'approvedVersion': approved.version if approved else None,
            'staleFrom': stale_from}


def serialize_review(deal):
    review = current_review(deal)
    status = financial_status(deal)
    return {**status, 'currency': review.currency if review else 'USD',
            'fxRate': _num(review.fx_rate) if review else None,
            'fxAsOf': review.fx_as_of.isoformat() if review and review.fx_as_of else '',
            'fxSource': (review.fx_source or '') if review else '',
            'newerBusiness': review.newer_business if review else False,
            'newerBusinessNote': (review.newer_business_note or '') if review else '',
            'addbacks': review_addbacks(review),
            'approvedAt': review.approved_at.isoformat() if review and review.approved_at else None,
            'updatedAt': review.updated_at.isoformat() if review else None,
            'approvedBy': (review.approved_by.full_name or review.approved_by.email) if review and review.approved_by else None}


def verified_sde_usd(deal):
    """Adjusted SDE of the latest year in the approved financial review, in USD; None when unavailable."""
    review = current_review(deal)
    status = review_status(deal, review) if review else None
    if status is None or status['state'] != 'approved':
        return None
    periods = status['periods']
    if not periods:
        return None
    latest = max(periods, key=lambda p: period_key(p['year']))
    if latest['adjustedSde'] is None:
        return None
    value = Decimal(str(latest['adjustedSde']))
    if review.currency != 'USD':
        value = value * review.fx_rate
    return value


# ---- spreadsheet extraction -------------------------------------------------------------------

def _match_metric(label):
    text = re.sub(r'\s+', ' ', str(label or '').strip().lower())
    for key, aliases in HEADER_ALIASES.items():
        if text in aliases:
            return key
    return None


def _year(value):
    match = re.fullmatch(r'(?:fy\s*)?((?:19|20)\d{2})(?:\.0)?', str(value or '').strip().lower())
    return int(match.group(1)) if match else None


def _grid(path):
    suffix = Path(path).suffix.lower()
    if suffix == '.csv':
        with open(path, newline='', encoding='utf-8-sig', errors='replace') as handle:
            return [row for row in csv.reader(handle)]
    if suffix == '.xlsx':
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            return [list(row) for row in workbook.worksheets[0].iter_rows(values_only=True, max_row=200, max_col=40)]
        finally:
            workbook.close()
    return []


def extract_rows(path):
    """Find a Year x (Revenue/Gross Profit/SDE/EBITDA) table in either orientation. Returns client rows or []."""
    return rows_from_grid(_grid(path))


def rows_from_grid(grid):
    """Client rows from a table (a list of rows of cells), in either orientation, or []."""
    grid = [list(r) for r in grid if r and any(c not in (None, '') for c in r)]
    # Orientation A: header row has metric names, one row per year.
    for index, header in enumerate(grid):
        columns = {i: _match_metric(c) for i, c in enumerate(header)}
        year_col = next((i for i, c in enumerate(header) if str(c or '').strip().lower() in ('year', 'fiscal year', 'period')), None)
        if year_col is not None and any(columns.values()):
            rows = []
            for line in grid[index + 1:]:
                year = _year(line[year_col] if year_col < len(line) else None)
                if year:
                    rows.append({'year': year, **{key: line[i] for i, key in columns.items() if key and i < len(line)}})
            if rows:
                return rows
    # Orientation B: header row has years, one row per metric.
    for index, header in enumerate(grid):
        years = {i: _year(c) for i, c in enumerate(header) if _year(c)}
        if len(years) >= 1:
            rows = {year: {'year': year} for year in years.values()}
            for line in grid[index + 1:]:
                key = _match_metric(line[0] if line else None)
                if key:
                    for i, year in years.items():
                        if i < len(line):
                            rows[year][key] = line[i]
            if any(len(r) > 1 for r in rows.values()):
                return list(rows.values())
    return []


# ---- PDF statements ---------------------------------------------------------------------------

MAX_PDF_PAGES = 30
VALUE_RE = re.compile(r'^(?:\(?-?\$?\d[\d,]*(?:\.\d+)?\)?|fy\s?(?:19|20)\d{2})$', re.I)
AMOUNT_RE = re.compile(r'\(?-?\$?\d[\d,]*(?:\.\d+)?\)?')
AI_KEYS = ('revenue', 'cogs', 'grossProfit', 'sde', 'ebitda', 'netIncome')
MAX_AI_TEXT = 12000  # of all page text sent to the AI
EXTRACT_SYSTEM = (
    'You read the yearly figures stated in the text of a financial statement. Copy each figure exactly as written; '
    'never calculate, estimate or convert. Give each row the page it is on. Reply with JSON only: {"rows": [{"year": '
    '2024, "page": 1, "revenue": "1,000,000", "cogs": "", "grossProfit": "", "sde": "", "ebitda": "", '
    '"netIncome": ""}]}, leaving out what the text does not state, or {"rows": []} if it states none.')


class UnreadablePdf(Exception):
    pass


class LockedPdf(UnreadablePdf):
    pass


def _place(values, columns):
    """The figures of one line put under the years of the header line (x centres `columns`): a figure under no year
    (a Note column, a % column) is left out; None when two figures sit under one year (ambiguous)."""
    half = min((b - a for a, b in zip(columns, columns[1:])), default=120) / 2
    cells = [''] * len(columns)
    for word in values:
        middle = (word[0] + word[2]) / 2
        index = min(range(len(columns)), key=lambda i: abs(columns[i] - middle))
        if abs(columns[index] - middle) > half:
            continue
        if cells[index]:
            return None
        cells[index] = word[4]
    return cells


def _words_grid(page):
    """Rows of a page's words: words on one line (within 3 points) left to right, as [label, value, value...]. Below a
    line of years, each figure goes in the column of the year it sits under, so an empty cell ("-" or blank) leaves
    that year empty instead of shifting the next figure into it."""
    words = sorted(page.get_text('words'), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines = []
    for word in words:
        middle = (word[1] + word[3]) / 2
        if lines and abs(lines[-1][0] - middle) <= 3:
            lines[-1][1].append(word)
        else:
            lines.append([middle, [word]])
    grid, columns = [], None
    for _, line in lines:
        label, values = [], []
        for word in sorted(line, key=lambda w: w[0]):
            if VALUE_RE.match(word[4]):
                values.append(word)
            elif not values:
                label.append(word[4])
        texts = [w[4] for w in values]
        if values and all(_year(t) for t in texts):  # a header line of years: the columns of the lines below
            columns = [(w[0] + w[2]) / 2 for w in values]
        elif columns and values:
            texts = _place(values, columns) or []
        grid.append([' '.join(label), *texts])
    return grid


def pdf_pages(path):
    """[(page number, text, rows found on the page)]. Raises UnreadablePdf."""
    import pymupdf

    try:
        document = pymupdf.open(path)
    except Exception as exc:
        raise UnreadablePdf(str(exc))
    if document.needs_pass:
        document.close()
        raise LockedPdf('password-protected')
    pages = []
    try:
        for number, page in enumerate(document, start=1):
            if number > MAX_PDF_PAGES:
                break
            text = page.get_text()
            rows = []
            try:
                for table in page.find_tables().tables:
                    rows = rows_from_grid(table.extract())
                    if rows:
                        break
            except Exception:
                rows = []
            if not rows and text.strip():
                rows = rows_from_grid(_words_grid(page))
            pages.append((number, text, rows))
    except Exception as exc:  # a damaged page: the broker enters the figures
        raise UnreadablePdf(str(exc))
    finally:
        document.close()
    return pages


def _page_amounts(text):
    found = set()
    for token in AMOUNT_RE.findall(text):
        try:
            amount = to_amount(token, 'amount')
        except FinancialError:
            continue
        if amount is not None:
            found.add(amount)
    return found


def ai_rows(deal, name, pages):
    """The AI's reading of page text, accepted only when every year and amount is on the page it cites. [] if none."""
    from operations.ai import AiBlocked, ai_complete, extract_json, quick_calls

    texts, used = {}, 0
    for number, text, _ in pages:
        text = ' '.join(text.split())
        if text and used < MAX_AI_TEXT:
            texts[number] = text[:MAX_AI_TEXT - used]
            used += len(texts[number])
    amounts = {number: _page_amounts(text) for number, text in texts.items()}

    def parse(reply):
        data = extract_json(reply)
        rows = data.get('rows') if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError('expected {"rows": [{"year": 2024, "page": 1, "revenue": "..."}]}')
        return rows

    def validate(reply):
        try:
            rows = parse(reply)
        except ValueError as exc:
            return str(exc) or 'not valid JSON'
        for row in rows:
            page, year = row.get('page'), _year(row.get('year'))
            if page not in texts:
                return f'page {page} is not in the document'
            if not year or str(year) not in texts[page]:
                return f'year {row.get("year")} is not on page {page}'
            for key in AI_KEYS:
                if row.get(key) in (None, ''):
                    continue
                try:
                    amount = to_amount(row[key], key)
                except FinancialError:
                    return f'{key} "{row[key]}" is not a number'
                if amount not in amounts[page]:
                    return f'{key} {row[key]} for {year} is not on page {page}'
        return None

    if not texts:
        return []
    prompt = 'Read the yearly figures in this financial statement.\n' + json.dumps(
        {'pages': [{'page': n, 'text': t} for n, t in texts.items()]}, ensure_ascii=False)
    try:
        with quick_calls():
            reply = ai_complete('financial_extract', prompt, system=EXTRACT_SYSTEM, deal=deal, agent='financial_reader',
                                confidential=True, use_cache=False, validate=validate)
    except AiBlocked:  # also AiRejected: nothing usable, so the broker enters the figures
        return []
    rows = []
    for row in parse(reply):
        values = {key: row[key] for key in AI_KEYS if row.get(key) not in (None, '')}
        if values:
            rows.append({'year': _year(row['year']), **values,
                         'sourceNote': f'Read by AI from {name}, page {row["page"]}'[:255]})
    return rows


NO_TABLE = 'File saved. No Year / Revenue / SDE / EBITDA table was recognised, so please enter the figures below.'


def has_figures(deal):
    """Whether the deal's financial review (draft or approved) already holds figures."""
    review = deal.financial_reviews.order_by('-version').first()
    return review is not None and review.lines.exists()


def import_statement(deal, stored, user):
    """Turn an uploaded statement (.xlsx, .csv or a text PDF) into an unverified draft review. Returns a notice for
    the broker. A PDF fills the review only while it has no figures: a statement uploaded after the broker entered,
    verified or approved figures is kept as evidence and changes nothing (no AI reading either)."""
    from django.conf import settings

    path = Path(settings.PRIVATE_MEDIA_ROOT) / stored.storage_key
    name = stored.original_name
    where = ''
    if path.suffix.lower() == '.pdf':
        try:
            pages = pdf_pages(path)
        except LockedPdf:
            return 'File saved, but the PDF is password-protected, so its figures cannot be read. Please enter them below.'
        except UnreadablePdf:
            return 'File saved, but the PDF could not be read. Please enter the figures below.'
        if not any(text.strip() for _, text, _ in pages):
            return 'File saved. This PDF has no readable text (it may be a scan). Please enter the figures below.'
        found = next(((number, rows) for number, _, rows in pages if rows), None)
        keep = has_figures(deal)
        if found:
            number, rows = found
            where = f', page {number}'
            if keep:
                return (f'File saved. Figures were found in {name}{where} but not filled in, because the financial '
                        'review already has figures. Check those against this statement.')
            rows = [{**r, 'sourceNote': f'Extracted from {name}, page {number}'[:255]} for r in rows]
        elif keep:
            return 'File saved. The figures already in the financial review were kept; check them against this statement.'
        else:
            rows = ai_rows(deal, name, pages)
            if rows:
                pages_used = sorted({r['sourceNote'].rsplit('page ', 1)[-1] for r in rows}, key=int)
                where = f' (read by AI, page{"s" if len(pages_used) > 1 else ""} {", ".join(pages_used)})'
    else:
        try:
            rows = extract_rows(path)
        except Exception:
            rows = []
        rows = [{**r, 'sourceNote': f'Extracted from {name}'[:255]} for r in rows]
    if not rows:
        return NO_TABLE
    try:
        rows = [{**r, 'brokerVerified': False} for r in rows]
        save_rows(deal, rows, user=user, source_file=stored)
    except FinancialError as exc:
        return f'File saved, but the figures could not be read automatically ({exc}). Please enter them below.'
    return f'Extracted {len(rows)} year(s) from {name}{where}. Check each figure against the statement and tick "Verified".'


import_spreadsheet = import_statement  # the earlier name
