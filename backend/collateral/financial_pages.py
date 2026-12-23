"""The CIM's financial pages (Track B2), built by code from the approved financial review only.

* Financial Summary: key figures for the latest period and a chart of revenue, SDE and EBITDA by period;
* Revenue & Margin Trends: revenue and gross profit beside the margins, over two or more periods (D88);
* Profit & Loss Summary: every period, with growth and gross, EBITDA and SDE margins;
* Earnings Bridge: how the latest period's result becomes the (adjusted) SDE, as a waterfall and a table (D88);
* SDE Worksheet: how the results add up to the (adjusted) SDE, with the accepted add-backs; only when there are
  add-backs or SDE components to show;
* Summary (the closing page): the same key figures again, beside the deal's code name.

Every block here carries source 'financials'. On each save the blocks are rebuilt from the review (`rebuild`), so
neither the broker nor the AI can change a figure; a page's text stays theirs. The calculation is the review's own
(deals.financials.compute_period), so the CIM shows the same adjusted figures the review approved. Each page's takeaway
line and its footnote (currency, periods, definitions, basis) are written by code from the same figures.
"""
from datetime import date

from deals.financials import TTM, compute_period, current_review, fingerprint, period_name, review_addbacks, operating_costs
from deals.financials import _rows_for_calc

from .blocks import clean_block

SUMMARY, PROFIT_LOSS, WORKSHEET = 'financial-summary', 'profit-and-loss', 'sde-worksheet'
CLOSING = 'deal-summary'  # the closing Summary page: the same key figures, with the deal's code name (B3)
TRENDS, BRIDGE = 'revenue-and-margins', 'earnings-bridge'
WORKING = 'working-capital'
KEYS = (SUMMARY, TRENDS, PROFIT_LOSS, BRIDGE, WORKSHEET, WORKING, CLOSING)
TITLES = {SUMMARY: 'Financial Summary', TRENDS: 'Revenue & Margin Trends', PROFIT_LOSS: 'Profit & Loss Summary',
          BRIDGE: 'Earnings Bridge', WORKSHEET: 'SDE Worksheet', WORKING: 'Working Capital', CLOSING: 'Summary'}
LAYOUTS = {SUMMARY: 'kpis', TRENDS: 'charts', PROFIT_LOSS: 'table', BRIDGE: 'bridge', WORKSHEET: 'table', WORKING: 'table', CLOSING: 'kpis'}
SHORT = {'Depreciation & amortization': 'D&A', 'Owner compensation': 'Owner comp.'}  # on the bridge's narrow columns
MAX_BRIDGE_ADDBACKS = 4  # shown one by one on the bridge; the rest together
SYMBOLS = {'USD': '$', 'CAD': '$', 'AUD': '$', 'MXN': '$', 'EUR': '€', 'GBP': '£'}
MAX_PERIODS = 9  # a table has at most 10 columns: the label column and nine periods
NONE = '—'
EXPENSE_ROWS = (('Payroll', 'payroll'), ('Marketing', 'marketing'), ('Fulfillment & shipping', 'fulfillment'), ('Rent & occupancy', 'occupancy'), ('Other operating costs', 'otherOpex'))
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

def is_forecast(row):
    """A fiscal year that has not begun yet: management's forecast, never a result."""
    return row['year'] != TTM and int(row['year']) > date.today().year


def _name(row):
    return f'{period_name(row)} forecast' if is_forecast(row) else period_name(row)


def _periods(review, forecasts=False):
    """[(row, computed)] oldest first (the TTM last), at most MAX_PERIODS (the latest), and the accepted add-backs. Years
    that have not begun are forecasts: left out unless asked for (only the Profit & Loss Summary shows them, labelled)."""
    rows = [row for row in _rows_for_calc(review) if forecasts or not is_forecast(row)][-MAX_PERIODS:]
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


def _change(value):
    return f'{abs(value):.1f}%'


def _a(value):
    """"an" before 8, 11, 18 and 80-something percent, "a" otherwise."""
    whole = str(int(abs(value)))
    return 'an' if whole.startswith('8') or whole in ('11', '18') else 'a'


def _story(periods, addbacks):
    """The Financial Summary's takeaway line, from the figures: growth (or decline) and the latest earnings margin."""
    row, calc = periods[-1]
    when, growth = period_name(row), _growth(periods)
    sde_label, _ = _labels(addbacks)
    margin = share(calc['adjustedSde'], row.get('revenue'))
    same = growth is not None and growth[1].startswith(when)
    earned = '' if margin is None else f'{_a(margin)} {percent(margin)} {sde_label} margin' + ('' if same else f' in {when}') if margin >= 0 else \
        f'{sde_label} was negative in {when}'
    if growth and growth[0] is not None:
        year = growth[1].split(' ')[0]
        moved = f'Revenue grew {_change(growth[0])} in {year}' if growth[0] > 0 else \
            f'Revenue declined {_change(growth[0])} in {year}' if growth[0] < 0 else f'Revenue was level in {year}'
        return moved + (f', with {earned}' if earned.startswith(('a ', 'an ')) else f'; {earned}' if earned else '')
    return (earned[:1].upper() + earned[1:]) if earned else f'Results for {when}'


def footnote(review, periods, addbacks, forecasts=()):
    """What a reader needs to read the figures: the currency, the periods, what SDE and EBITDA are, and their basis."""
    names = [period_name(r) for r, _ in periods]
    parts = [_currency_note(review)]
    if any(r['year'] == TTM for r, _ in periods):
        parts.append('TTM: the trailing twelve months.')
    if any(c['adjustedSde'] is not None for _, c in periods):
        parts.append("SDE: seller's discretionary earnings, before interest, taxes, depreciation, amortization and one "
                     "owner's compensation.")
    if any(c['adjustedEbitda'] is not None for _, c in periods):
        parts.append('EBITDA: earnings before interest, taxes, depreciation and amortization.')
    if addbacks:
        parts.append('Adjusted figures include the accepted add-backs only.')
    if forecasts:
        parts.append(f"Forecast years ({', '.join(forecasts)}) are management's own projections, not results.")
    parts.append(f"Source: the company's financial statements, {names[0]}{'' if len(names) == 1 else f' to {names[-1]}'}; not audited.")
    return ' '.join(parts)


def _summary(review, periods, addbacks):
    sde_label, ebitda_label = _labels(addbacks)
    tiles = _tiles(review, periods, addbacks)
    series = [('Revenue', [r.get('revenue') for r, _ in periods]), (sde_label, [c['adjustedSde'] for _, c in periods]),
              (ebitda_label, [c['adjustedEbitda'] for _, c in periods])]
    blocks = []
    if tiles:
        blocks.append({'type': 'kpis', 'source': 'financials', 'items': tiles})
    shown = _series(series)
    if shown:
        blocks.append({'type': 'chart', 'source': 'financials', 'title': 'Results by period', 'chartType': 'bar',
                       'categories': [period_name(r) for r, _ in periods], 'series': shown, 'format': 'money',
                       'currency': review.currency})
    return _story(periods, addbacks), '', blocks


def _series(named):
    return [{'name': name, 'values': [chart_value(v) for v in values]} for name, values in named
            if any(v is not None for v in values)]


def _cagr(periods):
    """(annual growth %, "2022 to 2025") over three or more consecutive fiscal years, or None."""
    years = sorted((row['year'], row.get('revenue')) for row, _ in periods if row['year'] != TTM and row.get('revenue'))
    if len(years) < 3 or years[0][1] <= 0 or years[-1][1] <= 0:
        return None
    span = int(years[-1][0]) - int(years[0][0])
    if span < 2:
        return None
    return ((float(years[-1][1]) / float(years[0][1])) ** (1 / span) - 1) * 100, f'{years[0][0]} to {years[-1][0]}'


def _trends(review, periods, addbacks):
    """Revenue and gross profit beside the margins, with how each moved from the first period to the last."""
    if len(periods) < 2:
        return None
    sde_label, ebitda_label = _labels(addbacks)
    names = [period_name(r) for r, _ in periods]
    margins = [('Gross margin', [share(r.get('grossProfit'), r.get('revenue')) for r, _ in periods]),
               (f'{ebitda_label} margin', [share(c['adjustedEbitda'], r.get('revenue')) for r, c in periods]),
               (f'{sde_label} margin', [share(c['adjustedSde'], r.get('revenue')) for r, c in periods])]
    lines = [{'name': n, 'values': [None if v is None else round(v, 1) for v in values]} for n, values in margins
             if sum(v is not None for v in values) >= 2]
    results = _series([('Revenue', [r.get('revenue') for r, _ in periods]),
                       ('Gross profit', [r.get('grossProfit') for r, _ in periods])])
    if not lines or not results:
        return None
    tiles = []
    growth, cagr = _growth(periods), _cagr(periods)
    if cagr:
        tiles.append({'label': 'Revenue growth a year', 'value': f'{cagr[0]:+.1f}%', 'note': f'{cagr[1]}, compound'})
    elif growth and growth[0] is not None:
        tiles.append({'label': 'Revenue growth', 'value': f'{growth[0]:+.1f}%', 'note': growth[1]})
    moves = []
    for name, values in margins:
        known = [(n, v) for n, v in zip(names, values) if v is not None]
        if len(known) >= 2:
            tiles.append({'label': name, 'value': percent(known[-1][1]), 'note': f'{known[-1][0]}; {percent(known[0][1])} in {known[0][0]}'})
            moves.append((name, known))
    name, known = moves[0]
    first, last = known[0], known[-1]
    way = 'rose' if last[1] - first[1] > 0.05 else 'fell' if first[1] - last[1] > 0.05 else 'held'
    lede = f'{name} held at {percent(last[1])} from {first[0]} to {last[0]}' if way == 'held' else \
        f'{name} {way} from {percent(first[1])} in {first[0]} to {percent(last[1])} in {last[0]}'
    moved = _drivers(review, periods, addbacks)
    if moved:
        lede, blocks = moved
        return lede, '', blocks + [{'type': 'chart', 'source': 'financials', 'title': 'Revenue and gross profit', 'chartType': 'bar', 'categories': names,
                                    'series': results, 'format': 'money', 'currency': review.currency}]
    blocks = [{'type': 'chart', 'source': 'financials', 'title': 'Revenue and gross profit' if len(results) > 1 else 'Revenue',
               'chartType': 'bar', 'categories': names, 'series': results, 'format': 'money', 'currency': review.currency},
              {'type': 'chart', 'source': 'financials', 'title': 'Margins (% of revenue)', 'chartType': 'line',
               'categories': names, 'series': lines, 'format': 'percent'},
              {'type': 'kpis', 'source': 'financials', 'items': tiles[:4]}]
    return lede, '', blocks


def _drivers(review, periods, addbacks):
    """(takeaway line, [waterfall, its table]) of what moved SDE from the first period to the last (datasets.drivers), or None."""
    from .datasets import drivers

    sde_label, _ = _labels(addbacks)
    steps = drivers({'periods': [_short_name(r) for r, _c in periods], 'revenue': [r.get('revenue') for r, _c in periods], 'grossProfit': [r.get('grossProfit') for r, _c in periods],
                     'sde': [c['adjustedSde'] for _r, c in periods], 'sdeLabel': sde_label})
    if not steps:
        return None
    currency = review.currency
    change = steps[-1]['value'] - steps[0]['value']
    if abs(change) < 1:
        return None
    chart = {'type': 'chart', 'source': 'financials', 'title': f'What moved {sde_label}', 'chartType': 'waterfall', 'categories': [s['label'][:40] for s in steps],
             'series': [{'name': 'Amount', 'values': [chart_value(s['value']) for s in steps]}], 'totals': [0, len(steps) - 1], 'format': 'money', 'currency': currency}
    table = {'type': 'table', 'source': 'financials', 'columns': ['Driver', currency, 'How it is worked out'],
             'rows': [[s['label'][:40], money(s['value'], currency), s['how'] or 'approved figure'] for s in steps]}
    way = 'rise' if change > 0 else 'fall'
    lead = max(steps[1:-1], key=lambda s: s['value'] * (1 if change > 0 else -1))
    said = {'Sales growth': ('Sales growth explains', 'Lower sales explain'), 'Gross margin': ('A higher gross margin explains', 'A lower gross margin explains'),
            'Other costs, net': ('Lower other costs explain', 'Higher other costs explain')}[lead['label']][0 if change > 0 else 1]
    lede = f"{said} {money(abs(lead['value']), currency, compact=True)} of the {money(abs(change), currency, compact=True)} {way} in {sde_label} since {_short_name(periods[0][0])}"
    return lede, [chart, table]


def _short_name(row):
    import re

    return re.sub(r'\s*\((?:ending\s+)?([^)]*)\)', r' \1', period_name(row)).strip()


def _bridge_steps(row, calc, addbacks):
    """[(label, amount, is a total)] from the period's result to its (adjusted) SDE, or None when there is nothing to
    bridge or the steps would not add up to the approved SDE."""
    sde_label, ebitda_label = _labels(addbacks)
    mine = [a for a in addbacks if a['period'] == row['year']]

    def added(applies):
        found = {}
        for a in mine:
            if a['appliesTo'] in applies:
                found[a['description']] = found.get(a['description'], 0) + a['amount']
        ranked = sorted(found.items(), key=lambda item: -abs(item[1]))
        rows = [(name, amount, False) for name, amount in ranked[:MAX_BRIDGE_ADDBACKS]]
        rest = sum(amount for _name, amount in ranked[MAX_BRIDGE_ADDBACKS:])
        return rows + ([('Other add-backs', rest, False)] if rest else [])

    if calc['calculatedSde'] is not None:
        steps = [('Net income', row['netIncome'], True)]
        steps += [(label, row[key], False) for label, key in COMPONENT_ROWS[1:] if row[key]]
        steps += added(('ebitda', 'both'))
        steps.append((ebitda_label, calc['calculatedEbitda'], True))
        steps += [('Owner compensation', row['ownerComp'], False)] if row['ownerComp'] else []
        steps += added(('sde',))
    elif row.get('sde') is not None and mine:
        steps = [('Reported SDE', row['sde'], True)] + added(('ebitda', 'both')) + added(('sde',))
    else:
        return None
    steps.append((sde_label, calc['adjustedSde'], True))
    running = 0
    for _label, amount, total in steps:
        if total and running and abs(running - amount) > 1:
            return None
        running = amount if total else running + amount
    return steps if sum(1 for s in steps if not s[2]) else None


def _bridge(review, periods, addbacks):
    row, calc = periods[-1]
    steps = _bridge_steps(row, calc, addbacks)
    if not steps:
        return None
    currency, when = review.currency, period_name(row)
    chart = {'type': 'chart', 'source': 'financials', 'title': f'From {steps[0][0].lower()} to {steps[-1][0]}, {when}',
             'chartType': 'waterfall', 'categories': [SHORT.get(label, label)[:40] for label, _amount, _t in steps],
             'series': [{'name': 'Amount', 'values': [chart_value(a) for _l, a, _t in steps]}],
             'totals': [i for i, step in enumerate(steps) if step[2]], 'format': 'money', 'currency': currency}
    # with few periods the table beside the chart is the whole reconciliation, so it needs no page of its own (combined)
    table = _reconciled(periods, addbacks, currency) if combined(periods) else None
    table = table or {'type': 'table', 'source': 'financials', 'columns': [currency, when], 'rows': [[label, money(amount, currency)] for label, amount, _t in steps]}
    adjustments = sum(a['amount'] for a in addbacks if a['period'] == row['year'])
    first, last = steps[0], steps[-1]
    lede = f'{last[0]} of {money(last[1], currency, compact=True)} in {when}, from {first[0].lower() if first[0] == "Net income" else first[0]} of ' \
           f'{money(first[1], currency, compact=True)}'
    if adjustments:
        lede += f' and {money(adjustments, currency, compact=True)} of add-backs'
    return lede, '', [chart, table]


def _profit_and_loss(review, periods, addbacks):
    currency = review.currency
    sde_label, ebitda_label = _labels(addbacks)
    revenue = [r.get('revenue') for r, _ in periods]
    years = {r['year']: r.get('revenue') for r, _ in periods if r['year'] != TTM}
    growth = [None if r['year'] == TTM or r.get('revenue') is None or not years.get(r['year'] - 1)
              else share(r['revenue'] - years[r['year'] - 1], years[r['year'] - 1]) for r, _ in periods]
    lines = [
        ('Revenue', revenue, 'money'),
        ('Revenue growth', growth, 'percent'),
        ('Cost of goods sold', [r.get('cogs') for r, _ in periods], 'money'),
        ('Gross profit', [r.get('grossProfit') for r, _ in periods], 'money'),
        ('Gross margin', [share(r.get('grossProfit'), r.get('revenue')) for r, _ in periods], 'percent'),
        *[(label, [r.get(key) for r, _ in periods], 'money') for label, key in EXPENSE_ROWS],
        ('Operating costs', [operating_costs(r) for r, _ in periods], 'money'),
        # what the add-backs give back, so gross profit less operating costs and the add-backs is the EBITDA below (D91)
        ('EBITDA add-backs', [sum(a['amount'] for a in addbacks if a['period'] == r['year'] and a['appliesTo'] in ('ebitda', 'both')) or None
                              if operating_costs(r) is not None else None for r, _ in periods], 'money'),
        (ebitda_label, [c['adjustedEbitda'] for _, c in periods], 'money'),
        ('EBITDA margin', [share(c['adjustedEbitda'], r.get('revenue')) for r, c in periods], 'percent'),
        (sde_label, [c['adjustedSde'] for _, c in periods], 'money'),
        ('SDE margin', [share(c['adjustedSde'], r.get('revenue')) for r, c in periods], 'percent'),
    ]
    rows = [[label] + [money(v, currency) if kind == 'money' else percent(v) for v in values]
            for label, values, kind in lines if any(v is not None for v in values) and not (label in dict(EXPENSE_ROWS) and not any(values))]
    columns = [currency] + [_name(r) for r, _ in periods]
    detailed = [r for r, _ in periods if operating_costs(r) is not None and r.get('revenue')]
    if detailed and len(columns) < 9:  # what each line is of revenue, beside the latest period that has them all
        latest = detailed[-1]
        known = {'Revenue': latest['revenue'], 'Cost of goods sold': latest.get('cogs'), 'Gross profit': latest.get('grossProfit'), 'Operating costs': operating_costs(latest),
                 **{label: latest.get(key) for label, key in EXPENSE_ROWS}, **{label: calc[key] for r, calc in periods if r is latest for label, key in ((ebitda_label, 'adjustedEbitda'), (sde_label, 'adjustedSde'))}}
        columns.append(f'% of revenue, {_name(latest)}')
        rows = [row + ['' if known.get(row[0]) is None else percent(share(known[row[0]], latest['revenue']))] for row in rows]
    table = {'type': 'table', 'source': 'financials', 'columns': columns, 'rows': rows}
    # Under the table: the latest period's margins and growth as tiles (the slide shows them when they fit).
    periods = [p for p in periods if not is_forecast(p[0])] or periods
    revenue = [r.get('revenue') for r, _ in periods]
    row, calc = periods[-1]
    when = period_name(row)
    tiles = []
    gross = share(row.get('grossProfit'), row.get('revenue'))
    if gross is not None:
        tiles.append({'label': 'Gross margin', 'value': percent(gross), 'note': when})
    tiles += [t for t in _tiles(review, periods, addbacks) if t['label'] in ('SDE margin', 'Revenue growth')]
    # Two or more periods have the trends page with these figures: the table then has the page to itself.
    blocks = [table] + ([{'type': 'kpis', 'source': 'financials', 'items': tiles}] if tiles and len(periods) < 2 else [])
    span = f'{period_name(periods[0][0])} to {when}' if len(periods) > 1 else when
    final = money(revenue[-1], currency, compact=True)
    lede = f'Revenue of {final} in {when}' + (f', with {_a(gross)} {percent(gross)} gross margin' if gross is not None else f', {span}')
    return lede, '', blocks


MOST_COMBINED = 3


def combined(periods):
    return 2 <= len(periods) <= MOST_COMBINED


def _worksheet(review, periods, addbacks):
    """The reconciliation on a page of its own, for more periods than fit beside the bridge."""
    table = _reconciled(periods, addbacks, review.currency)
    return table and ("How the results add up to Seller's Discretionary Earnings (SDE) in each period", '', [table])


def _reconciled(periods, addbacks, currency):
    """Each column adds up to that period's EBITDA and adjusted SDE. A period with every SDE component entered is recast from
    net income; a period without them starts from its reported SDE. Accepted add-backs count in every period. None when there
    is nothing to reconcile."""
    sde_label, ebitda_label = _labels(addbacks)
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
            values = [row.get(key) if use else None for use, (row, _) in zip(recast, periods)]
            if key == 'netIncome' or any(values):
                rows.append([label] + cells(values))
    rows += addback_rows(('ebitda', 'both'))
    if any(recast):
        rows.append([ebitda_label] + cells([calc['calculatedEbitda'] if use else None for use, (_, calc) in zip(recast, periods)]))
    if any(recast) and any(row.get('ownerComp') for row, _ in periods):
        rows.append(['Owner compensation'] + cells([row.get('ownerComp') if use else None
                                                    for use, (row, _) in zip(recast, periods)]))
    rows += addback_rows(('sde',))
    rows.append([sde_label] + cells([calc['adjustedSde'] for _, calc in periods]))
    return {'type': 'table', 'source': 'financials', 'columns': [currency] + [period_name(r) for r, _ in periods], 'rows': rows}


def working_days(row):
    """{'stock', 'receivable', 'payable', 'cycle', 'net'}: how long cash is tied up, from the period's balances and its results. None
    unless all three balances and both results are entered. Year-end balances, not averages."""
    revenue, cost = row.get('revenue'), row.get('cogs')
    if cost is None and revenue is not None and row.get('grossProfit') is not None:
        cost = revenue - row['grossProfit']
    receivables, inventory, payables = (row.get(k) for k in ('receivables', 'inventory', 'payables'))
    if None in (receivables, inventory, payables) or not revenue or not cost or revenue <= 0 or cost <= 0:
        return None
    stock, owed, owing = (round(float(a) / float(b) * 365) for a, b in ((inventory, cost), (receivables, revenue), (payables, cost)))
    return {'stock': stock, 'receivable': owed, 'payable': owing, 'cycle': stock + owed - owing, 'net': receivables + inventory - payables}


def _working(review, periods, addbacks):
    """What the business ties up to run: the balances by period, and the days from paying for stock to being paid for it."""
    known = [(r, working_days(r)) for r, _c in periods if working_days(r)]
    if not known:
        return None
    currency, (row, days) = review.currency, known[-1]
    when = period_name(row)
    cells = lambda values: [money(v, currency) for v in values]  # noqa: E731
    table = {'type': 'table', 'source': 'financials', 'columns': [currency] + [period_name(r) for r, _d in known], 'rows': [
        ['Accounts receivable'] + cells([r['receivables'] for r, _d in known]), ['Inventory'] + cells([r['inventory'] for r, _d in known]),
        ['Accounts payable'] + cells([-r['payables'] for r, _d in known]), ['Net working capital'] + cells([d['net'] for _r, d in known]),
        ['% of revenue'] + [percent(share(d['net'], r['revenue'])) for r, d in known]]}
    chart = {'type': 'chart', 'source': 'financials', 'title': f'Days cash is tied up, {when}', 'chartType': 'waterfall', 'categories': ['Stock on hand', 'Paid by customers', 'Paid to suppliers', 'Cash cycle'],
             'series': [{'name': 'Days', 'values': [days['stock'], days['receivable'], -days['payable'], days['cycle']]}], 'totals': [3], 'format': 'number'}
    rate = share(days['net'], row['revenue'])
    lede = f"Cash is tied up for {days['cycle']} days, about {percent(rate)} of revenue" if days['cycle'] > 0 else f"Suppliers and customers fund the stock: the cash cycle is {days['cycle']} days"
    return lede, '', [chart, table]


def _closing(review, periods, addbacks):
    """The closing Summary's figures: the key-figure tiles alone (the page's text comes from the outline)."""
    tiles = _tiles(review, periods, addbacks)
    if not tiles:
        return None
    return _story(periods, addbacks), f'Key figures for {period_name(periods[-1][0])}.', [
        {'type': 'kpis', 'source': 'financials', 'items': tiles}]


def build_pages(review):
    """[{key, title, layout, body, blocks}] for an approved review (empty for None or a review without periods)."""
    if review is None:
        return []
    periods, addbacks = _periods(review)
    if not periods:
        return []
    pages = []
    everything, _ = _periods(review, forecasts=True)
    note = footnote(review, periods, addbacks)
    forecasts = [str(row['year']) for row, _calc in everything if is_forecast(row)]
    for key, build in ((SUMMARY, _summary), (TRENDS, _trends), (PROFIT_LOSS, _profit_and_loss), (BRIDGE, _bridge),
                       (WORKSHEET, _worksheet), (WORKING, _working), (CLOSING, _closing)):
        built = build(review, everything if key == PROFIT_LOSS else periods, addbacks)
        if built is None:
            continue
        lede, body, blocks = built
        blocks = [clean_block(block, f'{TITLES[key]} block {n}') for n, block in enumerate(blocks, start=1)]
        pages.append({'key': key, 'title': TITLES[key], 'layout': LAYOUTS[key], 'body': body, 'lede': lede,
                      'footnote': footnote(review, periods, addbacks, forecasts) if key == PROFIT_LOSS and forecasts else note,
                      'blocks': blocks})
    return pages


def built_blocks(deal):
    """{page key: financial blocks} from the approved review; empty while the review is not approved."""
    return {page['key']: page['blocks'] for page in build_pages(approved_review(deal))}


def rebuild(pages, deal):
    """The pages with every financial block, takeaway line and footnote replaced by the ones built from the approved
    review. A financial page keeps its own text and its other blocks; the figures come first. Figures from the review on
    any other page are refused."""
    fresh_pages = {page['key']: page for page in build_pages(approved_review(deal))}
    built, out = {key: page['blocks'] for key, page in fresh_pages.items()}, []
    for number, page in enumerate(pages, start=1):
        blocks = page.get('blocks') or []
        if page.get('key') not in KEYS:
            if any(b.get('source') == 'financials' for b in blocks):
                raise FinancialPageError(f'Page {number}: figures from the financial review can only be on the '
                                         'financial pages (Financial Summary, Profit & Loss Summary, SDE Worksheet, '
                                         'Summary, and the trend and bridge pages).')
            out.append(page)
            continue
        fresh = built.get(page['key'], []) + [b for b in blocks if b.get('source') != 'financials']
        page = {k: v for k, v in page.items() if k not in ('blocks', 'lede', 'footnote')}
        for field in ('lede', 'footnote'):
            if fresh_pages.get(page['key'], {}).get(field):
                page[field] = fresh_pages[page['key']][field]
        if fresh:
            page['blocks'] = fresh
        out.append(page)
    return out


def synced(pages, deal, before=None):
    """(pages, titles of what changed): the CIM's pages with its financial pages as the approved review now gives them, everything
    else as it is. A page the review `before` had no data for (a reconciliation, the working capital) is added where the
    outline puts it; a page without data any more goes; the opening page's key figures follow. A page the broker removed stays
    removed. No AI: the words on the other pages are not touched."""
    from .cim import draft_pages
    from .outline import EXECUTIVE, FINANCIAL, _financial

    review = approved_review(deal)
    fresh = {p['key']: p for p in draft_pages({'pages': [{**p, 'section': EXECUTIVE if k == SUMMARY else FINANCIAL} for k, p in _financial(deal)[0].items() if k != CLOSING]})}
    known = {p['key'] for p in build_pages(before)} if before is not None else set(KEYS)
    out, changed = [], []
    for page in pages:
        key = page.get('key')
        if key not in KEYS or key == CLOSING:
            out.append(page)
        elif key in fresh:
            mine = {**page, **({'title': fresh[key]['title']} if page.get('title') in (*TITLES.values(), 'EBITDA & SDE Reconciliation') else {})}
            others = [b for b in page.get('blocks') or [] if b.get('source') != 'financials']
            mine.update({k: fresh[key][k] for k in ('lede', 'footnote') if fresh[key].get(k)}, blocks=fresh[key]['blocks'] + others)
            if any(mine.get(k) != page.get(k) for k in ('title', 'lede', 'blocks')):
                changed.append(mine['title'])
            out.append(mine)
        else:
            changed.append(f"{page.get('title')} (removed)")
    order = (TRENDS, PROFIT_LOSS, BRIDGE, WORKSHEET, WORKING)
    for key in order:
        if key not in fresh or key in known or any(p.get('key') == key for p in out):
            continue
        earlier = [i for i, p in enumerate(out) if p.get('key') in (SUMMARY, *order[:order.index(key)])]
        inside = [i for i in earlier if out[i].get('section') == FINANCIAL]
        later = next((i for i, p in enumerate(out) if p.get('key') in order[order.index(key) + 1:] or p.get('section') in ('Growth & Transition', 'Appendix')), len(out))
        out.insert(inside[-1] + 1 if inside else later, fresh[key])
        changed.append(f"{fresh[key]['title']} (added)")
    opening = next((i for i, p in enumerate(out) if p.get('key') == 'executive-summary'), None)
    if opening is not None and before is not None:
        page = _opening(out[opening], before, review)
        if page != out[opening]:
            out[opening] = page
            changed.insert(0, page.get('title') or 'Executive Summary')
    return out, changed


def _opening(page, before, review):
    """The opening page with its key figures and snapshot rows of the review `before` replaced by those of the current one."""
    import re

    old, new = ({re.sub(r'^Adjusted ', '', t['label']): t for t in _tiles(r, *_periods(r))} for r in (before, review))
    body, snapshot = page.get('body') or '', [list(r) for r in page.get('snapshot') or []]
    for name, was in old.items():
        now = new.get(name)
        if not now:
            continue
        title = lambda t: f"{t['label']} ({t['note']})" if t.get('note') else t['label']  # noqa: E731
        snapshot = [[title(now), now['value']] if row == [title(was), was['value']] else row for row in snapshot]
        line = re.compile(rf"(?m)^(\s*[•-]\s*)\+?{re.escape(was['value'].lstrip('+'))}(\s*\|[^|\n]*\b{re.escape(name)}\b[^|\n]*)(\|[^\n]*)?$")
        body = line.sub(lambda m: m.group(1) + now['value'].lstrip('+') + m.group(2) + (f"| {now['note']}" if m.group(3) else ''), body)
    return {**page, 'body': body, **({'snapshot': snapshot} if snapshot else {})}


def mismatched(deal, pages):
    """Page numbers whose financial figures differ from the approved review's (or carry figures without one)."""
    built = built_blocks(deal)
    return [number for number, page in enumerate(pages, start=1) if page.get('key') in KEYS
            and [b for b in page.get('blocks') or [] if b.get('source') == 'financials'] != built.get(page['key'], [])]
