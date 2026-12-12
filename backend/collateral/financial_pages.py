"""The CIM's financial pages (Track B2), built by code from the approved financial review only.

* Financial Summary: key figures for the latest period and a chart of revenue, SDE and EBITDA by period;
* Profit & Loss Summary: every period, with gross, EBITDA and SDE margins;
* SDE Worksheet: how the results add up to the (adjusted) SDE, with the accepted add-backs; only when there are
  add-backs or SDE components to show;
* Summary (the closing page): the same key figures again, beside the deal's code name.

Every block here carries source 'financials'. On each save the blocks are rebuilt from the review (`rebuild`), so
neither the broker nor the AI can change a figure; a page's text stays theirs. The calculation is the review's own
(deals.financials.compute_period), so the CIM shows the same adjusted figures the review approved.
"""
from deals.financials import TTM, compute_period, current_review, fingerprint, period_name, review_addbacks
from deals.financials import _rows_for_calc

from .blocks import clean_block

SUMMARY, PROFIT_LOSS, WORKSHEET = 'financial-summary', 'profit-and-loss', 'sde-worksheet'
CLOSING = 'deal-summary'  # the closing Summary page: the same key figures, with the deal's code name (B3)
KEYS = (SUMMARY, PROFIT_LOSS, WORKSHEET, CLOSING)
TITLES = {SUMMARY: 'Financial Summary', PROFIT_LOSS: 'Profit & Loss Summary', WORKSHEET: 'SDE Worksheet', CLOSING: 'Summary'}
LAYOUTS = {SUMMARY: 'kpis', PROFIT_LOSS: 'table', WORKSHEET: 'table', CLOSING: 'kpis'}
SYMBOLS = {'USD': '$', 'CAD': '$', 'AUD': '$', 'MXN': '$', 'EUR': '€', 'GBP': '£'}
MAX_PERIODS = 9  # a table has at most 10 columns: the label column and nine periods
NONE = '—'
COMPONENT_ROWS = (('Net income', 'netIncome'), ('Interest', 'interest'), ('Taxes', 'taxes'),
                  ('Depreciation & amortization', 'da'))


class FinancialPageError(ValueError):
    pass


def approved_review(deal):
    """The current financial review when it is approved and unchanged since; otherwise None."""
    review = current_review(deal)
    if review is not None and review.approved_at and review.approved_hash == fingerprint(review):
        return review
    return None


# ---- formatting --------------------------------------------------------------------------------

def money(value, currency, compact=False):
    """$1,200,000 / ($5,000); compact: $1.2M / $350K."""
    if value is None:
        return NONE
    symbol, number = SYMBOLS.get(currency, ''), float(value)
    size = abs(number)
    if compact:
        text = (f'{size / 1e6:.1f}M' if size >= 999_500 else f'{size / 1e3:.0f}K' if size >= 1000 else f'{size:,.0f}')
        return f"{'-' if number < 0 else ''}{symbol}{text}"
    text = f'{symbol}{size:,.0f}'
    return f'({text})' if number < 0 else text


def share(part, whole):
    """Part of the whole as a percentage with one decimal, or None."""
    if part is None or not whole:
        return None
    return float(part) / float(whole) * 100


def percent(value):
    return NONE if value is None else f'{value:.1f}%'


def chart_value(value):
    if value is None:
        return None
    number = float(value)
    return int(number) if number == int(number) else round(number, 2)


# ---- the review's periods ----------------------------------------------------------------------

def _periods(review):
    """[(row, computed)] oldest first (the TTM last), at most MAX_PERIODS (the latest), and the accepted add-backs."""
    rows = _rows_for_calc(review)[-MAX_PERIODS:]
    addbacks = [a for a in review_addbacks(review, objects=True) if a['accepted']]
    return [(row, compute_period(row, addbacks)) for row in rows], addbacks


def _labels(addbacks):
    sde = 'Adjusted SDE' if addbacks else 'SDE'
    ebitda = 'Adjusted EBITDA' if any(a['appliesTo'] in ('ebitda', 'both') for a in addbacks) else 'EBITDA'
    return sde, ebitda


def _currency_note(review):
    note = f'Figures in {review.currency}.'
    if review.currency != 'USD' and review.fx_rate and review.fx_as_of:
        note += f' 1 {review.currency} = {float(review.fx_rate):.4f} USD as of {review.fx_as_of:%d %b %Y}.'
    return note


def _growth(periods):
    """Revenue growth of the latest fiscal year over the year before, when both are entered."""
    years = {row['year']: row for row, _ in periods if row['year'] != TTM}
    if not years:
        return None
    latest = max(years)
    before = years.get(latest - 1)
    if before is None or before.get('revenue') is None or years[latest].get('revenue') is None:
        return None
    change = share(years[latest]['revenue'] - before['revenue'], before['revenue'])
    return change, f'{latest} vs {latest - 1}'


def _tiles(review, periods, addbacks):
    """Key figures of the latest period (and revenue growth over the year before)."""
    currency = review.currency
    sde_label, ebitda_label = _labels(addbacks)
    row, calc = periods[-1]
    when = period_name(row)
    tiles = []
    if row.get('revenue') is not None:
        tiles.append({'label': 'Revenue', 'value': money(row['revenue'], currency, compact=True), 'note': when})
    if calc['adjustedSde'] is not None:
        tiles.append({'label': sde_label, 'value': money(calc['adjustedSde'], currency, compact=True), 'note': when})
    if calc['adjustedEbitda'] is not None:
        tiles.append({'label': ebitda_label, 'value': money(calc['adjustedEbitda'], currency, compact=True), 'note': when})
    margin = share(calc['adjustedSde'], row.get('revenue'))
    if margin is not None:
        tiles.append({'label': 'SDE margin', 'value': percent(margin), 'note': when})
    growth = _growth(periods)
    if growth is not None:
        tiles.append({'label': 'Revenue growth', 'value': f'{growth[0]:+.1f}%', 'note': growth[1]})
    return tiles


def _summary(review, periods, addbacks):
    sde_label, ebitda_label = _labels(addbacks)
    when = period_name(periods[-1][0])
    tiles = _tiles(review, periods, addbacks)
    series = [('Revenue', [r.get('revenue') for r, _ in periods]), (sde_label, [c['adjustedSde'] for _, c in periods]),
              (ebitda_label, [c['adjustedEbitda'] for _, c in periods])]
    blocks = []
    if tiles:
        blocks.append({'type': 'kpis', 'source': 'financials', 'items': tiles})
    shown = [{'name': name, 'values': [chart_value(v) for v in values]} for name, values in series
             if any(v is not None for v in values)]
    if shown:
        blocks.append({'type': 'chart', 'source': 'financials', 'title': 'Results by period', 'chartType': 'bar',
                       'categories': [period_name(r) for r, _ in periods], 'series': shown, 'format': 'money',
                       'currency': review.currency})
    first, last = period_name(periods[0][0]), when
    span = first if len(periods) == 1 else f'{first} to {last}'
    body = f"Results for {span}, from the company's financial statements. {_currency_note(review)}"
    if addbacks:
        body += ' Adjusted figures include the add-backs in the SDE Worksheet.'
    return body, blocks


def _profit_and_loss(review, periods, addbacks):
    currency = review.currency
    sde_label, ebitda_label = _labels(addbacks)
    revenue = [r.get('revenue') for r, _ in periods]
    lines = [
        ('Revenue', revenue, 'money'),
        ('Cost of goods sold', [r.get('cogs') for r, _ in periods], 'money'),
        ('Gross profit', [r.get('grossProfit') for r, _ in periods], 'money'),
        ('Gross margin', [share(r.get('grossProfit'), r.get('revenue')) for r, _ in periods], 'percent'),
        (ebitda_label, [c['adjustedEbitda'] for _, c in periods], 'money'),
        ('EBITDA margin', [share(c['adjustedEbitda'], r.get('revenue')) for r, c in periods], 'percent'),
        (sde_label, [c['adjustedSde'] for _, c in periods], 'money'),
        ('SDE margin', [share(c['adjustedSde'], r.get('revenue')) for r, c in periods], 'percent'),
    ]
    rows = [[label] + [money(v, currency) if kind == 'money' else percent(v) for v in values]
            for label, values, kind in lines if any(v is not None for v in values)]
    table = {'type': 'table', 'source': 'financials', 'columns': [currency] + [period_name(r) for r, _ in periods],
             'rows': rows}
    return f'Reported results by period, with margins. {_currency_note(review)}', [table]


def _worksheet(review, periods, addbacks):
    """Each column adds up to that period's adjusted SDE. A period with every SDE component entered is recast from
    net income; a period without them starts from its reported SDE. Accepted add-backs count in every period."""
    currency = review.currency
    sde_label, _ = _labels(addbacks)
    recast = [calc['calculatedSde'] is not None for _, calc in periods]
    reported = [not r and row.get('sde') is not None for r, (row, _) in zip(recast, periods)]
    if not addbacks and not any(recast):
        return None

    def cells(values):
        return [money(v, currency) for v in values]

    def addback_rows(applies):
        names = []
        for a in addbacks:
            if a['appliesTo'] in applies and a['description'] not in names:
                names.append(a['description'])
        rows = []
        for name in names:
            values = []
            for row, _ in periods:
                found = [a['amount'] for a in addbacks if a['description'] == name and a['period'] == row['year']
                         and a['appliesTo'] in applies]
                values.append(sum(found) if found else None)
            rows.append([name] + cells(values))
        return rows

    rows = []
    if any(reported):
        rows.append(['Reported SDE'] + cells([row['sde'] if use else None for use, (row, _) in zip(reported, periods)]))
    if any(recast):
        for label, key in COMPONENT_ROWS:
            rows.append([label] + cells([row.get(key) if use else None for use, (row, _) in zip(recast, periods)]))
    rows += addback_rows(('ebitda', 'both'))
    if any(recast):
        rows.append(['Owner compensation'] + cells([row.get('ownerComp') if use else None
                                                    for use, (row, _) in zip(recast, periods)]))
    rows += addback_rows(('sde',))
    rows.append([sde_label] + cells([calc['adjustedSde'] for _, calc in periods]))
    table = {'type': 'table', 'source': 'financials', 'columns': [currency] + [period_name(r) for r, _ in periods],
             'rows': rows}
    return f"How the results add up to Seller's Discretionary Earnings (SDE). {_currency_note(review)}", [table]


def _closing(review, periods, addbacks):
    """The closing Summary's figures: the key-figure tiles alone (the page's text comes from the outline)."""
    tiles = _tiles(review, periods, addbacks)
    if not tiles:
        return None
    return f'Key figures for {period_name(periods[-1][0])}.', [{'type': 'kpis', 'source': 'financials', 'items': tiles}]


def build_pages(review):
    """[{key, title, layout, body, blocks}] for an approved review (empty for None or a review without periods)."""
    if review is None:
        return []
    periods, addbacks = _periods(review)
    if not periods:
        return []
    pages = []
    for key, build in ((SUMMARY, _summary), (PROFIT_LOSS, _profit_and_loss), (WORKSHEET, _worksheet),
                       (CLOSING, _closing)):
        built = build(review, periods, addbacks)
        if built is None:
            continue
        body, blocks = built
        blocks = [clean_block(block, f'{TITLES[key]} block {n}') for n, block in enumerate(blocks, start=1)]
        pages.append({'key': key, 'title': TITLES[key], 'layout': LAYOUTS[key], 'body': body, 'blocks': blocks})
    return pages


def built_blocks(deal):
    """{page key: financial blocks} from the approved review; empty while the review is not approved."""
    return {page['key']: page['blocks'] for page in build_pages(approved_review(deal))}


def rebuild(pages, deal):
    """The pages with every financial block replaced by the one built from the approved review. A financial page
    keeps its own text and its other blocks; the figures come first. Figures from the review on any other page are
    refused."""
    built, out = built_blocks(deal), []
    for number, page in enumerate(pages, start=1):
        blocks = page.get('blocks') or []
        if page.get('key') not in KEYS:
            if any(b.get('source') == 'financials' for b in blocks):
                raise FinancialPageError(f'Page {number}: figures from the financial review can only be on the '
                                         'financial pages (Financial Summary, Profit & Loss Summary, SDE Worksheet, '
                                         'Summary).')
            out.append(page)
            continue
        fresh = built.get(page['key'], []) + [b for b in blocks if b.get('source') != 'financials']
        page = {k: v for k, v in page.items() if k != 'blocks'}
        if fresh:
            page['blocks'] = fresh
        out.append(page)
    return out


def mismatched(deal, pages):
    """Page numbers whose financial figures differ from the approved review's (or carry figures without one)."""
    built = built_blocks(deal)
    return [number for number, page in enumerate(pages, start=1) if page.get('key') in KEYS
            and [b for b in page.get('blocks') or [] if b.get('source') == 'financials'] != built.get(page['key'], [])]
