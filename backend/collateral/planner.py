"""Which design each page gets, and with what in it (D90). Between the words (the page's stored text, written by the AI writer or
the broker) and the drawing (collateral.compositions): this module writes no copy and sets no position.

A page keeps its text and its exhibits (collateral.datasets); the design is chosen here every time the deck is drawn, so an
edit, a revision or a restored version is laid out again for what it now says. slides_for() gives the slides of one page: its
text and its exhibits on one slide when a design holds all of both, otherwise the text on one and each group of exhibits on
its own. A design is taken only when everything fits at a readable size; a page never gets the design of the one before it
when another holds it as well."""
import re

from . import compositions as comp
from . import datasets as ds
from .drawing import picture_dpi
from .financial_pages import BRIDGE, CLOSING, PROFIT_LOSS, SUMMARY, TRENDS, WORKING, WORKSHEET, money
from .modules import from_text

MANAGEMENT = ds.MANAGEMENT
SDE_NOTE = "SDE is an adjusted figure (it adds back the owner's pay and other items), so these are not reported operating costs or operating profit."


# ---- figures in words ---------------------------------------------------------------------------------------------------------

def short_period(name):
    """"TTM (ending Nov 2026)" -> "TTM Nov 2026"."""
    return re.sub(r'\s*\((?:ending\s+)?([^)]*)(?:\)|$)', r' \1', str(name)).strip()


def _number_format(values, currency):
    from .pptx_builder import _number_format as form

    return form({'series': [{'values': values}], 'format': 'money', 'currency': currency})


def _ratio(part, whole):
    return None if part is None or not whole else float(part) / float(whole) * 100


def _percent(value, digits=1):
    return '—' if value is None else f'{value:.{digits}f}%'


def _neat(value):
    return int(value) if float(value) == int(value) else round(value, 1)


def _times(value):
    return f'{value:.1f}x'


def record_content(ctx, source, rows=None):
    """The approved results as a chart of revenue with what it earned lined up under it."""
    record = ctx['record']
    currency = record['currency']
    names = [short_period(p) for p in record['periods']]
    strip = []

    def add(label, values, strong=False):
        if any(v is not None for v in values):
            strip.append((label, values, strong))
    sde, ebitda = record['sdeLabel'], record['ebitdaLabel']
    add('Gross profit', [None if v is None else money(v, currency, compact=True) for v in record['grossProfit']])
    add('Gross margin', [None if v is None else _percent(_ratio(v, r)) for v, r in zip(record['grossProfit'], record['revenue'])])
    add(ebitda, [None if v is None else money(v, currency, compact=True) for v in record['ebitda']])
    add(f'{ebitda} margin', [None if v is None else _percent(_ratio(v, r)) for v, r in zip(record['ebitda'], record['revenue'])], not any(v is not None for v in record['sde']))
    add(sde, [None if v is None else money(v, currency, compact=True) for v in record['sde']])
    add(f'{sde} margin', [None if v is None else _percent(_ratio(v, r)) for v, r in zip(record['sde'], record['revenue'])], True)
    strip = [(label, [v or '—' for v in values], strong) for label, values, strong in strip]
    if rows:
        strip = [s for s in strip if s[0] in rows or s[2]][-3:]
    content = {'heading': 'Revenue and earnings by period', 'unit': currency, 'periods': names, 'values': [v or 0 for v in record['revenue']],
               'format': _number_format(record['revenue'], currency), 'strip': strip, 'source': source}
    years = [(i, int(p)) for i, p in enumerate(record['periods']) if re.fullmatch(r'20\d\d', p)]
    if len(years) >= 2 and years[-1][1] - years[-2][1] == 1 and record['revenue'][years[-2][0]]:
        a, b = years[-2][0], years[-1][0]
        change = (record['revenue'][b] / record['revenue'][a] - 1) * 100
        content['marker'] = (a, b, f'{change:+.1f}%')
    return content


# ---- exhibits as content --------------------------------------------------------------------------------------------------------

def channels_content(block, currency='USD'):
    data = block['data']
    rows = sorted(data['rows'], key=lambda r: -r['share'])
    period = data.get('period')
    if 'profit' not in rows[0]:
        return {'heading': block['title'], 'unit': period or '', 'source': block.get('note', ''), 'rows': [{'name': r['name'], 'share': r['share']} for r in rows]}
    revenue, profit = sum(r['revenue'] for r in rows), sum(r['profit'] for r in rows)
    return {'heading': 'Where revenue and gross profit come from', 'unit': f'{period}, {currency}' if period else currency, 'source': block.get('note', ''),
            'rows': [{'name': r['name'], 'share': r['share'], 'profitShare': r['profitShare'], 'revenue': money(r['revenue'], currency, compact=True), 'margin': f"{r['margin']:g}%",
                      'profit': money(r['profit'], currency, compact=True)} for r in rows],
            'total': {'revenue': money(revenue, currency, compact=True), 'margin': f'{profit / revenue * 100:.0f}%', 'profit': money(profit, currency, compact=True)},
            'finding': shift_finding(rows, revenue, currency)}


SHIFT = 5  # points of sales


def shift_finding(rows, revenue, currency):
    """What the mix is worth: sales that move from the channel with the lowest margin to the one with the highest. Plain arithmetic on the table."""
    best, worst = max(rows, key=lambda r: r['margin']), min(rows, key=lambda r: r['margin'])
    gain = SHIFT * (best['margin'] - worst['margin']) / 100
    if gain < 0.5 or worst['share'] < SHIFT:
        return ''
    return f"Each {SHIFT} points of sales that move from {_low(worst['name'])} to {_low(best['name'])} add about {gain:.1f} points of gross margin, or {money(revenue * gain / 100, currency, compact=True)} of gross profit."


def _low(name):
    """A channel's name inside a sentence: "Retail and wholesale" -> "retail and wholesale", "Amazon" and "DTC" as they are."""
    first = name.split(' ')[0]
    return name if first.isupper() or first.lower() == 'amazon' else name[:1].lower() + name[1:]


def worth_content(block):
    items = block['data']['items']
    shades = {0: 'p1', len(items) - 1: 'accent'}
    return {'heading': block['title'], 'unit': 'USD', 'items': [(i['label'], i['value'], shades.get(n, 'p2')) for n, i in enumerate(items)], 'format': '"$"#,##0',
            'figure': _times(block['data']['ratio']), 'finding': 'value for each dollar spent to win a customer', 'source': block.get('note', '')}


def cycle_content(block):
    items = block['data']['items']
    stock = next((i for i in items if i['label'].lower().startswith('stock')), None)
    terms = next((i for i in items if 'terms' in i['label'].lower()), None)
    finding = ''
    if stock and terms and stock['high'] > terms['high']:
        finding = f"Suppliers are paid in {terms['low']} to {terms['high']} days, so they fund only part of the {stock['high']} days of stock."
    colours = {id(stock): 'accent', id(terms): 'p1'}
    return {'heading': block['title'], 'unit': 'days', 'top': max(i['high'] for i in items) * 1.1, 'finding': finding, 'source': block.get('note', ''),
            'items': [(i['label'], i['low'], i['high'], colours.get(id(i), 'p3'), str(i['high']) if not i['low'] else f"{i['low']}–{i['high']}") for i in items]}


def sites_content(block):
    items = [i for i in block['data']['items'] if i.get('state')]
    if not items:
        return None
    states = {}
    for item in items:  # two sites in a state share its label
        states.setdefault(item['state'], []).append(item)
    return {'heading': 'Where the sites are', 'source': block.get('note', ''),
            'items': [{'state': code, 'figure': f"{sum(i['area'] for i in found):,.0f} sq ft", 'label': found[0]['place'].split(',')[0] + (f' and {len(found) - 1} more' if len(found) > 1 else ''),
                       'colour': 'p1' if n == 0 else 'p2'} for n, (code, found) in enumerate(states.items())]}


def flow_content(ctx, blocks):
    """From purchases to sites to channels. Drawn only when both ends are known, so no band is made up."""
    supplier, channels = blocks.get('supplier'), ctx['exhibits'].get('channels')
    sites, used = (blocks.get(r) or ctx['exhibits'].get(r) for r in ('sites', 'capacity'))
    if not supplier or not channels:
        return None
    share = supplier['data']['share']
    rows = sorted(channels['data']['rows'], key=lambda r: -r['share'])
    lines = []
    if sites:
        items = sites['data']['items']
        lines.append(f"{len(items)} site{'s' if len(items) > 1 else ''}, {sum(i['area'] for i in items):,.0f} sq ft")
    if used:
        lines.append(f"{used['data']['used']:g}% of capacity in use")
    period = channels['data'].get('period')
    return {'heading': 'From purchases to customers', 'unit': 'bands drawn to their share',
            'source': f"Management. Left: share of purchases. Right: share of revenue{f', {period}' if period else ''}.",
            'sources': [('Largest supplier', share, 'accent', 'accentWash'), ('All other suppliers', 100 - share, 'p2', 'p4')], 'middle': (ctx['company'], lines or ['Own operations']),
            'targets': [(r['name'], r['share'], comp.SHADES[min(n, 2)], 'p4') for n, r in enumerate(rows)]}


# ---- a title an exhibit can carry on its own: stated from its figures, nothing added ------------------------------------------------

def exhibit_title(role, blocks, ctx):
    if role == 'channels':
        rows = sorted(blocks['channels']['data']['rows'], key=lambda r: -r['share'])
        first = rows[0]
        if 'profitShare' in first:
            return f"{first['name']} brings {first['share']:g}% of revenue and {first['profitShare']:.0f}% of gross profit"
        return f"{first['name']} brings {first['share']:g}% of revenue"
    if role == 'mix':
        items = [i for i in blocks['mix']['data']['items'] if not i['label'].lower().startswith(('other', 'all other'))]
        top = sorted(items, key=lambda i: -i['value'])[:4]
        total = sum(i['value'] for i in top)
        what = 'products make' if len(top) > 1 else 'product makes'
        return f"The {len(top)} best-selling {what} up {total:g}% of sales"
    if role == 'operations':
        used, sites = blocks.get('capacity'), blocks.get('sites')
        if used:
            return f"{'The sites run' if sites and len(sites['data']['items']) > 1 else 'Production runs' if used['title'].startswith('Production') else 'The business runs'} at {used['data']['used']:g}% of capacity, which leaves {100 - used['data']['used']:g}% open"
        if sites:
            items = sites['data']['items']
            return f"{ctx['company']} works from {len(items)} site{'s' if len(items) > 1 else ''} with {sum(i['area'] for i in items):,.0f} square feet"
        stock = next((i for i in (blocks.get('cycle') or {'data': {'items': []}})['data']['items'] if i['label'].startswith('Stock')), None)
        held = f"stock on hand covers about {stock['high']} days" if stock else ''
        if blocks.get('supplier'):
            return f"The largest supplier provides {blocks['supplier']['data']['share']:g}% of purchases" + (f', and {held}' if held else '')
        return held[:1].upper() + held[1:] if held else 'How long each step of the supply chain takes'
    if role == 'panels' and blocks.get('media'):
        best = max(blocks['media']['data']['rows'], key=lambda r: r['return'])
        return f"{best['name']} returns the most, at {best['return']:g}x, on {best['spend']:g}% of media spend"
    if role == 'panels':
        if blocks.get('capacity') and blocks.get('sites'):
            return exhibit_title('operations', blocks, ctx)
        if blocks.get('worth'):
            return f"A customer is worth {_times(blocks['worth']['data']['ratio'])} what it costs to win one"
        return next(iter(blocks.values()))['title']
    return ''


GROUPS = (('mix', ('mix',)), ('market', ('market', 'demand', 'awareness', 'sizes')), ('channels', ('channels', 'worth')), ('operations', ('sites', 'cycle', 'supplier', 'capacity', 'team')),
          ('panels', ('sites', 'capacity', 'worth', 'media', 'split', 'split2', 'retention', 'concentration', 'team', 'parts', 'bars', 'history')))
MOST_PANELS = 3


def _whole_panel(block, source):
    data = block['data']
    items = [(i['label'], i['value']) for i in data['items']]
    total = sum(v for _l, v in items)
    share = 95 <= total <= 105
    return {'kind': 'split' if share and len(items) == 2 else 'bars', 'heading': block['title'], 'unit': data.get('unit') or ('% of total' if share else ''), 'items': items, 'source': source,
            'format': ('0.#"%"' if any(v % 1 for _l, v in items) else '0"%"') if share else '#,##0'}


def order_panel(ctx):
    """What the first order of a direct customer earns: its price, the goods, what it cost to win. Needs all three figures."""
    channels, worth = ctx['exhibits'].get('channels'), ctx['exhibits'].get('worth')
    if not channels or not worth:
        return None
    direct = next((r for r in channels['data']['rows'] if ds.kind_of(r['name']) == 'direct' and r.get('margin')), None)
    known = {i['label']: i['value'] for i in worth['data']['items']}
    order, cost = known.get('Average order'), known.get('Cost to acquire')
    if not direct or not order or not cost:
        return None
    goods = order * (1 - direct['margin'] / 100)
    left = order - goods - cost
    steps = [{'label': 'Average order', 'value': order, 'total': True}, {'label': 'Cost of goods', 'value': -goods}, {'label': 'Cost to acquire', 'value': -cost}, {'label': 'Left over', 'value': left, 'total': True}]
    return {'kind': 'steps', 'heading': 'What a first direct order earns', 'unit': 'USD', 'steps': steps, 'format': '"$"#,##0', 'labels': [f"{'–' if s['value'] < 0 else ''}${abs(s['value']):,.0f}" for s in steps],
            'finding': f"The first order {'covers' if left >= 0 else 'does not cover'} what it costs to win the customer.",
            'source': 'Management: order value, margin, paid-media cost. Calculated: the rest, before shipping, refunds and overhead.'}


def streams_panel(ctx):
    """Revenue by type: the direct channel divided into what recurs and what does not."""
    channels, recurring = ctx['exhibits'].get('channels'), ctx['exhibits'].get('recurring')
    if not channels or not recurring or 'revenue' not in channels['data']['rows'][0]:
        return None
    rows, share, items = channels['data']['rows'], recurring['data']['share'], []
    for row in rows:
        if ds.kind_of(row['name']) == 'direct':
            items += [('Direct subscriptions', row['revenue'] * share / 100), ('Direct single orders', row['revenue'] * (1 - share / 100))]
        else:
            items.append((row['name'], row['revenue']))
    if len(items) == len(rows):
        return None
    total = sum(v for _l, v in items)
    recurs = items[next(i for i, (l, _v) in enumerate(items) if l == 'Direct subscriptions')][1]
    values = [v / 1e6 for _l, v in items]
    return {'kind': 'bars', 'heading': 'Revenue by type', 'unit': f"{channels['data'].get('period') or ''}, {ctx['currency']}".strip(', '), 'items': sorted(zip([l for l, _v in items], values), key=lambda i: -i[1]),
            'format': '"$"0.0"M"', 'lead': 'Direct subscriptions', 'finding': f'{recurs / total * 100:.0f}% of all revenue comes from subscriptions.', 'source': 'Calculated: channel revenue and the subscription share.'}


def stay_panel(block):
    """How many of 100 subscribers are left if the monthly churn holds. Arithmetic on one rate, and it says so."""
    churn = block['data']['churn']
    months = (0, 3, 6, 12, 18, 24)
    left = [round(100 * (1 - churn / 100) ** m) for m in months]
    return {'kind': 'curve', 'heading': 'Of 100 subscribers, how many stay', 'unit': f'at {churn:g}% churn a month', 'items': [('Start' if not m else f'{m} mo.', v) for m, v in zip(months, left)], 'format': '0',
            'finding': f'At this rate a subscriber stays {100 / churn:.0f} months on average.', 'source': 'Calculated from the monthly churn; not cohort data.'}


def concentration_panel(block):
    items = block['data']['items']
    lead = items[0]
    if len(items) == 1:
        return {'kind': 'split', 'heading': block['title'], 'unit': '% of sales', 'items': [(lead['label'], lead['value']), ('All other customers', _neat(100 - lead['value']))], 'format': '0"%"', 'source': block.get('note', '')}
    return {'kind': 'bars', 'heading': block['title'], 'unit': '% of sales', 'items': [(i['label'], i['value']) for i in items], 'format': '0"%"', 'source': block.get('note', '')}


def team_panel(block):
    return {**_whole_panel(block, block.get('note', '')), 'kind': 'bars', 'unit': 'people', 'format': '0'}


def nearby(block):
    """Whether the sites are too close together for a map of the country: two or more, in one state."""
    items = block['data']['items']
    return len(items) > 1 and len({i.get('state') for i in items}) == 1


def panels_of(blocks, ctx):
    """The panels of a page's exhibits, the ones that say most first, at most MOST_PANELS."""
    found = []
    if blocks.get('sites'):  # the sites of one town compare by size; a map would show one dot
        items = [(i['place'].split(',')[0], i['area']) for i in blocks['sites']['data']['items']]
        found.append({'kind': 'bars', 'heading': 'Sites by floor area', 'unit': 'square feet', 'items': items, 'format': '#,##0', 'finding': f'{len(items)} sites, {sum(v for _n, v in items):,.0f} square feet in all.', 'source': blocks['sites'].get('note', '')})
    if blocks.get('capacity') and blocks.get('sites'):
        used = blocks['capacity']['data']['used']
        found.append({'kind': 'split', 'heading': blocks['capacity']['title'], 'unit': '% of capacity', 'items': [('In use', used), ('Open', _neat(100 - used))], 'format': '0"%"', 'source': blocks['capacity'].get('note', '')})
    if blocks.get('worth'):
        order = order_panel(ctx)
        worth = worth_content(blocks['worth'])
        found.append(order or {'kind': 'bars', 'heading': worth['heading'], 'unit': worth['unit'], 'items': [(n, v) for n, v, _c in worth['items']], 'format': worth['format'],
                               'finding': f"{worth['figure']} {worth['finding']}", 'source': worth['source']})
        streams = streams_panel(ctx)
        if streams:
            found.append(streams)
    if blocks.get('media'):
        b = blocks['media']
        found.append({'kind': 'media', 'heading': b['title'], 'unit': '', 'rows': b['data']['rows'], 'source': b.get('note', '')})
    for role in ('split', 'split2'):
        if blocks.get(role):
            found.append(_whole_panel(blocks[role], blocks[role].get('note', '')))
    if blocks.get('retention'):
        found.append(stay_panel(blocks['retention']))
    if blocks.get('concentration'):
        found.append(concentration_panel(blocks['concentration']))
    if blocks.get('team'):
        found.append(team_panel(blocks['team']))
    for role in ('parts', 'bars'):
        if blocks.get(role):
            found.append(_whole_panel(blocks[role], blocks[role].get('note', '')))
    if blocks.get('history'):
        found.append({'kind': 'history', 'heading': blocks['history']['title'], 'unit': '', 'items': [(i['when'], i['text']) for i in blocks['history']['data']['items']], 'source': ''})
    return found[:MOST_PANELS]


def _basis_only(block, data):
    worked = ' Calculated: shares, from the sales shown.' if 'Calculated' in block.get('note', '') else ''
    return data['basis'].split('. ')[0].rstrip('.') + '.' + worked


def own_growth(ctx):
    """The company's own growth, on its own basis, for the panel that stands apart from the market table."""
    record = ctx['record']
    years = [(p, v) for p, v in zip(record['periods'], record['revenue']) if v and re.fullmatch(r'20\d\d', p)] if record else []
    if len(years) < 2:
        return None
    (before, a), (last, b) = years[-2:]
    return {'heading': f"{ctx['company']}, on its own basis" if ctx['company'] else 'The company, on its own basis', 'value': f'{(b / a - 1) * 100:+.1f}%', 'label': f'revenue growth, {last} against {before}',
            'basis': 'All channels, from the company accounts. Another basis and period than the market figures, so not ranked with them.'}


def market_panels(blocks, sourced=True):
    """The market page without a table of brands: published sizes, each with its own basis, and what consumers say."""
    found = []
    if blocks.get('sizes'):
        found.append({'kind': 'figures', 'heading': blocks['sizes']['title'], 'unit': '', 'source': blocks['sizes'].get('note', '') if len(blocks['sizes']['data']['items']) > 1 else '',
                      'items': [(_money_text(i['value']), i['label'], (i['basis'] if sourced else i['basis'].split(';')[0]) + (f". Change {i['change']:+g}%" if 'change' in i else '')) for i in blocks['sizes']['data']['items']]})
    for role in ('demand', 'awareness'):
        if blocks.get(role):
            b = blocks[role]
            found.append({'kind': 'curve' if role == 'demand' else 'bars', 'heading': b['title'], 'unit': b['data'].get('unit', ''), 'items': [(i['label'], i['value']) for i in b['data']['items']], 'format': '0"%"',
                          'source': b.get('note', '') if sourced else ''})
    return found[:MOST_PANELS]


def exhibit_designs(group, blocks, ctx, base, text=None):
    """[(design, content)] of a group of exhibits, with the page's text in it when `text` (its modules) is given."""
    points = _points(text) if text else []
    base = {**base, 'takeaway': _takeaway(text)} if text else base
    if group == 'mix':
        block = blocks['mix']
        items = [(i['label'], i['value']) for i in block['data']['items']]
        mix = {'heading': block['title'], 'unit': block['data'].get('unit', ''), 'items': items, 'source': block.get('note', '')}
        content = {**base, 'mix': mix, 'points': points}
        pictures = _free_pictures(ctx, base['page'])
        if points:
            return [('portfolio', {**content, 'picture': pictures[0]['name']})] if pictures else [('portfolio', content)]
        return [('exhibit', {**base, 'points': [], 'chart': {'heading': mix['heading'], 'unit': mix['unit'], 'source': mix['source'], 'items': items, 'format': '0.#"%"' if any(v != int(v) for _n, v in items) else '0"%"', 'whole': True}})]
    if group == 'market':
        sourced = ctx.get('sources', True)  # a brokerage may leave the sources off its slides: the basis stays, it is what the figures mean
        if not blocks.get('market'):
            return [('panels', {**base, 'points': points, 'panels': market_panels(blocks, sourced)})]
        block = blocks['market']
        data = block['data']
        rows = [{'name': r['name'], 'sales': _money_text(r['sales']), 'share': r.get('share'), 'change': r.get('change'), 'whole': r.get('whole')} for r in data['rows']]
        note = block.get('note', '')
        if data['basis'].split('. ')[0].split(';')[0].rstrip('.').lower() not in note.lower():  # what the figures mean is always said
            note = f"{data['basis'].rstrip('.')}. {note}"
        content = {**base, 'points': points[:2], 'peers': {'heading': block['title'], 'unit': data.get('unit', ''), 'rows': rows, 'source': note if sourced else _basis_only(block, data)}}
        own = data.get('own') or own_growth(ctx)
        if own:
            content['own'] = {k: own.get(k, '') for k in ('heading', 'value', 'label', 'basis')}
        for role in ('demand', 'awareness'):
            if blocks.get(role):
                b = blocks[role]
                shades = ('p2', 'accent', 'p1')
                content[role] = {'heading': b['title'], 'unit': b['data'].get('unit', ''), 'source': b.get('note', '') if sourced else '',
                                 'items': [(i['label'], i['value'], shades[n % 3]) for n, i in enumerate(b['data']['items'])]}
        return [('market', content)]
    if group == 'channels':
        content = {**base, 'channels': channels_content(blocks['channels'], ctx['currency'])}
        worth = blocks.get('worth')
        if worth and 'profit' in blocks['channels']['data']['rows'][0]:
            content['worth'] = worth_content(worth)
        if text and text['steps']:
            content['stages'] = [_stage(s) for s in text['steps']]
            if text['paragraphs']:
                content['loop'] = text['paragraphs'][0].rstrip('.')
        else:
            content['points'] = points
        return [('model', content)]
    if group == 'operations':
        content = dict(base)
        flow = flow_content(ctx, blocks)
        if flow:
            content['flow'] = flow
        sites = sites_content(blocks['sites']) if blocks.get('sites') else None
        if sites:
            content['sites'] = sites
            if blocks.get('capacity') and not flow:
                used = blocks['capacity']['data']['used']
                content['use'] = {'heading': blocks['capacity']['title'], 'parts': [('In use', used, 'p2'), ('Open', _neat(100 - used), 'accent')]}
        if blocks.get('cycle'):
            content['cycle'] = cycle_content(blocks['cycle'])
        if blocks.get('team'):
            content['team'] = team_panel(blocks['team'])
        pictures = [p['name'] for p in _free_pictures(ctx, base['page'])]
        if pictures:
            content['pictures'] = pictures
            content['pixels'] = {p['name']: p['size'][0] for p in ctx['pictures'].get(base['page']) or []}
        if points:
            content['points'] = points
        return [('operations', content)] if any(content.get(k) for k in ('flow', 'sites', 'cycle')) else []
    if group == 'panels':
        panels = panels_of(blocks, ctx)
        content = {**base, 'points': points, 'panels': panels}
        found = [('panels', {**content, 'panels': panels[:n]}) for n in range(len(panels), 0, -1)] if text else [('panels', content)]
        if text and text['stats']:
            found = [(d, {**c, 'figures': _figures(text)}) for d, c in found]
        if list(blocks) == ['media']:
            found.insert(0, ('media', {**base, 'points': points, 'media': {'heading': panels[0]['heading'], 'rows': panels[0]['rows'], 'source': panels[0]['source']}}))
        return found
    return []


def _free_pictures(ctx, number):
    """The page's pictures that none of its slides has shown yet."""
    return [p for p in ctx['pictures'].get(number) or [] if p['name'] not in ctx['used']]


def _money_text(value):
    return f'${value / 1e9:.1f}bn' if value >= 999.5e6 else f'${value / 1e6:.0f}M' if value >= 1e6 else f'${value:,.0f}'


LEADING = re.compile(r'^(?P<value>[$€£]?\d[\d,.]*\+?\s?(?:%|x|[MKB]\b|million|billion)?(?:\s(?!of\b|in\b|each\b|a\b|per\b)[a-z]+)?|US only)[,:]?\s+(?P<label>.+)$')


def _stage(step):
    """A step whose text opens with a figure ("45+ flavors, from its own recipes") shows the figure large."""
    match = LEADING.match(step['text'].strip())
    if match:
        return {'title': step['title'], 'value': match.group('value').strip(), 'label': match.group('label').rstrip('.')}
    return {'title': step['title'], 'value': '', 'label': step['text'].rstrip('.')}


# ---- a page's own text ----------------------------------------------------------------------------------------------------------------

def _points(m):
    return [{'title': c['title'], 'text': c['text']} for c in m['cards']]


def _figures(m):
    return [(s['value'], s['label'], short_period(s['note']) if s['note'].startswith('TTM') else s['note']) for s in m['stats']]


def _takeaway(m):
    return {'label': m['takeaway'].get('label', ''), 'text': m['takeaway']['text']} if m.get('takeaway') else None


def _words(items):
    return sum(len(f"{i.get('title', '')} {i.get('text', '')}".split()) for i in items)


def text_designs(page, m, ctx, base):
    """[(design, content)] that hold all of a page's text, best first for what the text is."""
    points, figures, paragraphs = _points(m), _figures(m), [{'title': '', 'text': p} for p in m['paragraphs']]
    base = {**base, 'takeaway': _takeaway(m)}
    pictures, found = [p for p in ctx['pictures'].get(base['page']) or [] if picture_dpi(p['size'], *comp.PHOTO, False) >= comp.SHARP], []
    body = points or paragraphs
    if m['steps']:
        steps = [{'title': s['title'], 'text': s['text']} for s in m['steps']]
        if not figures:
            found.append(('chain', {**base, 'steps': steps, 'points': points}))
        found.append(('rows', {**base, 'points': steps + points}))
    if m['timeline'] and not figures:
        items = [{'title': i['title'], 'text': i['text']} for i in m['timeline']]
        found += [('timeline', {**base, 'milestones': items, 'points': points}), ('rows', {**base, 'points': items + points})]
    if m['table']:
        table = m['table']
        lanes = roadmap_lanes(table)
        if lanes and not points and not figures:
            lanes, source = with_worth(lanes, ctx)
            found.append(('roadmap', {**base, 'lanes': lanes, 'source': source}))
        if not points and not figures:
            found.append(('ledger', {**base, 'columns': table['columns'], 'rows': table['rows']}))
    if m['chart']:
        chart = m['chart']
        unit = {'%': '%'}.get(chart['unit'], chart['unit'] or '')
        fmt = '0.#"%"' if unit == '%' and any(i['value'] != int(i['value']) for i in chart['items']) else '0"%"' if unit == '%' else f'"{unit}"#,##0' if unit else '#,##0'
        whole = unit == '%' and 95 <= sum(i['value'] for i in chart['items']) <= 105
        content = {'heading': chart['title'] or page.get('title') or '', 'unit': '% of total' if whole else '', 'items': [(i['label'], i['value']) for i in chart['items']], 'format': fmt, 'whole': whole,
                   'source': MANAGEMENT}
        if not figures:
            found.append(('exhibit', {**base, 'chart': content, 'points': points}))
    if pictures and 1 <= len(body) <= 6 and not (figures or m['steps'] or m['table'] or m['chart'] or m['timeline']):
        found.insert(0, ('photo', {**base, 'points': body, 'picture': pictures[0]['name'], 'caption': pictures[0].get('caption', '')}))
    if figures and body and not (m['steps'] or m['table'] or m['chart'] or m['timeline']):
        if len(figures) <= 5:
            found.append(('rail', {**base, 'figures': figures, 'points': body}))
        if len(body) <= 4:
            found.append(('metrics', {**base, 'figures': figures, 'points': body}))
        if len(figures) <= 4:
            found.append(('numbered', {**base, 'figures': figures, 'points': points or body}))
    if figures and not body and not (m['steps'] or m['table'] or m['chart']):
        found.append(('metrics', {**base, 'figures': figures, 'points': []}))
    if not found and body:
        if 3 <= len(body) <= 5 and all(p['title'] for p in body) and len(body[0]['text'].split()) >= 12:
            found.append(('statement', {**base, 'points': body}))
        if 2 <= len(body) <= 6 and all(p['title'] for p in body):
            found.append(('columns', {**base, 'points': body}))
        if all(p['title'] for p in body):
            found.append(('rows', {**base, 'points': body}))
        if len(body) == 1:
            found.append(('photo', {**base, 'points': body, 'picture': pictures[0]['name']}) if pictures else ('statement_text', {**base, 'points': body}))
        else:
            found.append(('columns', {**base, 'points': body}))
    return found


WHEN = {'now': (0, 1), 'now to next': (0, 2), 'now and next': (0, 2), 'now to later': (0, 3), 'next': (1, 2), 'next to later': (1, 3), 'later': (2, 3)}


def roadmap_lanes(table):
    """The lanes of a growth table that says when: Initiative | Why it pays | Effect on operations | Depends on | When, and what
    one step is worth. None for the older three-column table, which stays a table."""
    names = [c.lower() for c in table['columns']]

    def column(*words):
        return next((i for i, n in enumerate(names) if any(w in n for w in words)), None)
    when, why, effect, needs, worth = column('when', 'timing'), column('pays', 'why'), column('effect', 'impact'), column('depends', 'waits'), column('worth')
    if None in (when, why, effect) or not 2 <= len(table['rows']) <= 5:
        return None
    lanes = []
    for row in table['rows']:
        span = WHEN.get(row[when].strip().lower().rstrip('.'))
        if span is None:
            return None
        lane = {'name': row[0], 'why': row[why], 'effect': row[effect], 'needs': row[needs] if needs is not None else '', 'span': span}
        if worth is not None and row[worth].strip():
            value, _sep, basis = row[worth].partition(': ')
            lane['worth'] = (value, basis)
        lanes.append(lane)
    return lanes


STEPS = (  # what an initiative is about -> the kind of channel it grows (datasets.kind_of)
    ('direct', re.compile(r'subscri|retention|repeat|\bdirect\b|\bDTC\b|website|online store|own store|e-?commerce', re.I)),
    ('marketplace', re.compile(r'marketplace|amazon', re.I)),
    ('retail', re.compile(r'retail|grocery|\bclub\b|wholesale|\bstores?\b|\bshops?\b|distribut', re.I)),
)
CAPACITY = re.compile(r'capacity|throughput|automation|production|\bplants?\b(?!-)|\boutput\b|\bshifts?\b|\blines?\b', re.I)
COST = re.compile(r'procure|sourcing|\bcosts?\b|packaging|margin|supplier', re.I)
STEP = 10  # per cent more sales of a channel, or points of capacity


def _one_step(name, ctx):
    """(value, basis) of one step of an initiative, worked out from the deck's own figures; None when they do not cover it."""
    channels, used = ctx['exhibits'].get('channels'), ctx['exhibits'].get('capacity')
    record, currency = ctx['record'], ctx['currency']
    if CAPACITY.search(name) and used and record and record['revenue'][-1] and record['grossProfit'][-1]:  # every step is counted in gross profit
        share = used['data']['used']
        if 0 < share <= 100 - STEP:
            return f"+{money(record['grossProfit'][-1] / share * STEP, currency, compact=True)}", f"gross profit from {STEP} more points of capacity, at today's sales and margin"
    if channels and 'profit' in channels['data']['rows'][0]:
        for kind, about in STEPS:
            row = next((r for r in channels['data']['rows'] if ds.kind_of(r['name']) == kind), None) if about.search(name) else None
            if row:
                return f"+{money(row['profit'] * STEP / 100, currency, compact=True)}", f"gross profit on {STEP}% more sales in this channel, at its {row['margin']:g}% margin"
    if COST.search(name) and record and record['revenue'][-1]:
        return f"+{money(record['revenue'][-1] / 100, currency, compact=True)}", f"gross profit for each point of gross margin, on {short_period(record['periods'][-1])} revenue"
    return None


def with_worth(lanes, ctx):
    """(lanes, source): each lane with what one step of it is worth, by plain arithmetic, when that can be said of at least two; a
    broker's own column stays as it is. The same sum is not printed twice."""
    basis = 'Management: initiatives and the figures behind them. Order and timing follow their dependencies; they are not a commitment, and the impact is an illustration, not a forecast.'
    if any(lane.get('worth') for lane in lanes):
        return lanes, basis
    found, seen = [], set()
    for lane in lanes:
        step = _one_step(lane['name'], ctx)
        found.append(None if step in seen else step)
        seen.add(step)
    if sum(1 for f in found if f) < 2:
        return lanes, basis
    period = (ctx['exhibits'].get('channels') or {}).get('data', {}).get('period')
    return [{**lane, **({'worth': f} if f else {})} for lane, f in zip(lanes, found)], basis + f" Calculated: gross profit of one step{f', channels on {period} figures' if period else ''}."


# ---- reasons, matched with the figure that proves them ------------------------------------------------------------------------------------

def _visuals(ctx):
    """[(pattern, value, label, chart)]: the figures of this deck that can stand beside a reason."""
    found, exhibits, record = [], ctx['exhibits'], ctx['record']
    if exhibits.get('channels') and 'profitShare' in exhibits['channels']['data']['rows'][0]:
        rows = sorted(exhibits['channels']['data']['rows'], key=lambda r: -r['share'])[:4]
        lead, period = rows[0], exhibits['channels']['data'].get('period')
        shades = ('accent', 'p2', 'p3', 'p4')
        found.append((re.compile(r'\bchannel|\bdirect\b|gross margin|\bwebsite\b|\bwholesale\b', re.I), f"{lead['profitShare']:.0f}%", f"of gross profit is {lead['name'][:1].lower() + lead['name'][1:]}{f', {period}' if period else ''}",
                      {'kind': 'stackbar', 'categories': ['Revenue', 'Gross profit'], 'names': 0.22,
                       'series': [{'name': r['name'], 'values': [r['share'], r['profitShare']], 'fill': [c, c]} for r, c in zip(rows, shades)]}))
    if record and len([v for v in record['sde'] if v]) >= 2 and all(v is None or v > 0 for v in record['sde']):
        known = [(short_period(p), v) for p, v in zip(record['periods'], record['sde']) if v is not None][-4:]
        growth = known[-1][1] / known[0][1]
        if growth >= 1.15:
            shades = ['p4', 'p3', 'p2', 'p1'][-len(known):]
            values = [v for _p, v in known]
            found.append((re.compile(r'\bearning|\bSDE\b|\bprofit(?:s|ab)|\bmargins? (?:rose|grew|wid|expan|improv)|\bgrow(?:th|s|ing)? (?:in |of )?(?:earn|sales|revenue)|revenue (?:grew|growth|rose)', re.I), _times(growth),
                          f"{record['sdeLabel']}, {known[-1][0]} against {known[0][0]}",
                          {'kind': 'column', 'categories': [f"{record['sdeLabel']} {p}" for p, _v in known], 'gap': 80, 'top': max(values) * 1.36, 'format': _number_format(values, ctx['currency']),
                           'series': [{'name': record['sdeLabel'], 'values': values, 'fill': shades}]}))
    if exhibits.get('worth'):
        items = exhibits['worth']['data']['items']
        ends = [items[0], items[-1]]
        found.append((re.compile(r'\bacquisition|lifetime|pay(?:s)? back|worth', re.I), _times(exhibits['worth']['data']['ratio']), 'customer value to acquisition cost',
                      {'kind': 'bar', 'categories': [i['label'] for i in ends], 'top': ends[0]['value'] * 1.2, 'format': '"$"#,##0', 'names': 0.27,
                       'series': [{'name': 'USD', 'values': [i['value'] for i in ends], 'fill': ['p1', 'p3']}]}))
    if exhibits.get('recurring'):
        share = exhibits['recurring']['data']['share']
        found.append((re.compile(r'subscriptions?\b|recurring|\brecurs', re.I), f'{share:g}%', 'of direct revenue recurs' if exhibits.get('channels') else 'of revenue recurs',
                      {'kind': 'stackbar', 'categories': ['Revenue'], 'names': 0.0, 'series': [{'name': 'Subscriptions', 'values': [share], 'fill': 'p1'}, {'name': 'Single orders', 'values': [100 - share], 'fill': 'p3'}]}))
    if exhibits.get('capacity'):
        used = exhibits['capacity']['data']['used']
        found.append((re.compile(r'capacity|\bplants?\b|utili[sz]ation', re.I), f'{100 - used:g}%', 'of production capacity is open' if exhibits['capacity']['title'].startswith('Production') else 'of capacity is open',
                      {'kind': 'stackbar', 'categories': ['Capacity'], 'names': 0.0, 'series': [{'name': 'In use', 'values': [used], 'fill': 'p2'}, {'name': 'Open', 'values': [100 - used], 'fill': 'accent'}]}))
    return found


def reasons_designs(m, ctx, base):
    """The reasons that have a figure in this deck lead with it and its chart; the others follow in short. Without enough
    figures, a numbered list."""
    cards, figures = _points(m), _figures(m)
    visuals, rows, further = _visuals(ctx), [], []
    left = list(cards)
    for pattern, value, label, chart in visuals:  # each figure takes the reason that is most about it: named in its title, else in its text
        about = sorted(((len(set(w.lower() for w in pattern.findall(c['title']))), len(set(w.lower() for w in pattern.findall(c['text']))), -i, c) for i, c in enumerate(left)), key=lambda t: t[:3], reverse=True)
        if about and len(rows) < 3 and (about[0][0] or about[0][1]):
            card = about[0][3]
            left.remove(card)
            rows.append({**card, 'value': value, 'label': label, 'chart': chart, 'lead': not rows})
    further += [{**c, 'value': ''} for c in left]
    lost = [f for f in figures if not _shown(f[0], ctx, base['page'])]
    further += [{'title': label, 'text': note or '', 'value': value} for value, label, note in lost]
    found = []
    if len(rows) == 3 and len(further) <= 3:
        source = 'Reported: revenue and gross profit. Adjusted: SDE. Calculated: ratios and shares. Management: all other figures.'
        found.append(('highlights', {**base, 'rows': rows, 'further': further, 'source': source}))
    found.append(('numbered', {**base, 'points': cards, 'figures': figures[:4], 'takeaway': _takeaway(m)}))
    return found


def _shown(value, ctx, page):
    """True when another page of the deck shows this figure: then a page that has no room for it loses nothing."""
    return any(value in text for number, text in ctx['texts'].items() if number != page)


# ---- the accounts ---------------------------------------------------------------------------------------------------------------------------

TOTAL = re.compile(r'^(?:net income|reported sde|(?:adjusted )?(?:ebitda|sde))$', re.I)


def _table_content(page, base):
    table = next((b for b in page.get('blocks') or [] if b['type'] == 'table'), None)
    if table is None:
        return None
    strong = [i for i, r in enumerate(table['rows']) if re.search(r'^(?:revenue|gross profit|operating costs|net working capital|(?:adjusted )?(?:ebitda|sde))$', r[0], re.I)]
    return {**base, 'columns': [short_period(c) for c in table['columns']], 'rows': table['rows'], 'strong': strong, 'source': page.get('footnote') or ''}


def financial_designs(page, ctx, base):
    key, note = page['key'], page.get('footnote') or ''
    blocks = page.get('blocks') or []
    record = ctx['record']
    waterfall = next((b for b in blocks if b['type'] == 'chart' and b['chartType'] == 'waterfall'), None)
    charts = [b for b in blocks if b['type'] == 'chart' and b['chartType'] != 'waterfall']
    tiles = [(i['value'], i['label'], i.get('note', '')) for b in blocks if b['type'] == 'kpis' for i in b['items']]
    found = []
    if key == SUMMARY and record:
        content = {**base, 'record': record_content(ctx, note)}
        content.update(_costs(record))
        found.append(('performance', content))
    if key == TRENDS and waterfall:
        table = next((b for b in blocks if b['type'] == 'table'), None)
        how = {r[0]: r[2] for r in table['rows'] if len(r) > 2} if table else {}
        found.append(('drivers', {**base, 'drivers': _waterfall_content(waterfall, note, ctx['currency'], how)}))
    if key == BRIDGE and waterfall:
        table = next(b for b in blocks if b['type'] == 'table')
        periods = [short_period(c) for c in table['columns'][1:]]
        found.append(('bridge', {**base, 'bridge': {**_waterfall_content(waterfall, note, ctx['currency']), 'rows': table['rows'], 'strong': [i for i, r in enumerate(table['rows']) if TOTAL.search(r[0])], 'periods': periods if len(periods) > 1 else [],
                                                    'tableHeading': 'The same steps in every period' if len(periods) > 1 else f"{table['columns'][0]}, {periods[0]}", 'tableUnit': table['columns'][0] if len(periods) > 1 else ''}}))
    if key == WORKING and waterfall:
        table = next(b for b in blocks if b['type'] == 'table')
        steps = _waterfall_content(waterfall, note, ctx['currency'])['steps']
        for step in steps:
            step['total'] = step['label'] == 'Cash cycle'
        net, rate = table['rows'][3][-1], table['rows'][4][-1]
        days = [round(s['value']) for s in steps]
        found.append(('panels', {**base, 'panels': [
            {'kind': 'steps', 'heading': short_period(waterfall['title']), 'unit': 'days', 'steps': steps, 'format': '0', 'labels': [f"{'–' if d < 0 else ''}{abs(d)}" for d in days], 'source': 'Calculated: period-end balances, 365 days.'},
            {'kind': 'table', 'heading': 'What is tied up', 'unit': table['columns'][0], 'columns': [''] + [short_period(c) for c in table['columns'][1:]], 'rows': table['rows'], 'strong': [3], 'source': note}],
            'points': [{'title': 'What growth needs', 'text': f'At {rate} of revenue, each $1.0M of added sales ties up about {money(float(rate.rstrip("%")) * 10000, ctx["currency"], compact=True)} of working capital.'},
                       {'title': 'How it has moved', 'text': f"Net working capital went from {table['rows'][3][1]} ({table['rows'][4][1]} of revenue) in {short_period(table['columns'][1])} to {net} ({rate}) in {short_period(table['columns'][-1])}."} if len(table['columns']) > 2
                       else {'title': 'What it is', 'text': f'Receivables and stock less what suppliers are owed come to {net}.'},
                       {'title': 'Where cash can be freed', 'text': _freed(table, days, ctx['currency'])}]}))
    if charts and key in (SUMMARY, TRENDS):
        from .pptx_builder import _number_format as form

        found.append(('pair', {**base, 'figures': tiles, 'source': note, 'charts': [
            {'heading': c.get('title') or 'Results', 'unit': c.get('currency') or '%', 'categories': [short_period(n) for n in c['categories']], 'series': c['series'], 'format': form(c)} for c in charts]}))
    if key in (PROFIT_LOSS, WORKSHEET):
        content = _table_content(page, base)
        if content:
            found.append(('schedule', content))
    if key == CLOSING and tiles:
        found.append(('metrics', {**base, 'figures': tiles, 'points': [{'title': '', 'text': page['body']}] if page.get('body') else []}))
    return found


def _freed(table, days, currency):
    """What ten days less of the larger balance, the stock or what customers owe, would free."""
    stock, owed, paid = days[0], days[1], abs(days[2])
    row, held = (1, stock) if stock >= owed else (0, owed)
    amount = float(re.sub(r'[^\d.]', '', table['rows'][row][-1]) or 0)
    worth = money(amount / held * 10, currency, compact=True) if held else money(0, currency)
    if row:
        return f'Stock is held for {stock} days and suppliers wait {paid}. Each 10 days less stock would free about {worth}.'
    return f'Customers and payers take {owed} days to pay and suppliers wait {paid}. Each 10 days sooner would free about {worth}.'


def _waterfall_content(chart, note, currency, how=None):
    totals = chart.get('totals') or []
    values = chart['series'][0]['values']
    steps = [{'label': short_period(n), 'value': v or 0, 'total': i in totals, 'how': '' if i in totals else (how or {}).get(n, '')} for i, (n, v) in enumerate(zip(chart['categories'], values))]
    labels = [money(s['value'], currency, compact=True) if s['total'] else ('+' if s['value'] >= 0 else '–') + money(abs(s['value']), currency, compact=True) for s in steps]
    return {'heading': short_period(chart.get('title') or ''), 'unit': currency, 'steps': steps, 'labels': labels, 'format': _number_format(values, currency), 'source': note}


def _costs(record):
    """What each dollar of revenue went to, and what the record shows, when gross profit and SDE are known and positive."""
    rows = [(short_period(p), r, g, s) for p, r, g, s in zip(record['periods'], record['revenue'], record['grossProfit'], record['sde'])]
    if any(None in row for row in rows) or any(r <= 0 or not 0 <= s <= g <= r for _p, r, g, s in rows):
        return {}
    label, rows = record['sdeLabel'], rows[-4:]
    goods = [round(100 - g / r * 100) for _p, r, g, _s in rows]
    own = [round(s / r * 100) for _p, r, _g, s in rows]
    cost = {'heading': 'How each dollar of revenue was used', 'unit': '% of revenue', 'periods': [p.split(' ')[0] if p.startswith('TTM') else p for p, *_rest in rows],
            'parts': [('Cost of goods', goods, 'p3'), ('Other costs, net*', [100 - a - b for a, b in zip(goods, own)], 'p2'), (label, own, 'accent')],
            'source': f'Calculated. *Gross profit less {label}. {SDE_NOTE}'}
    if len(rows) < 2:
        return {'cost': cost}
    (p0, r0, g0, s0), (p1, r1, g1, s1) = rows[0], rows[-1]
    notes = []
    if r1 > r0 and s1 > s0:
        added = (s1 - s0) / (r1 - r0) * 100
        before = s0 / r0 * 100
        notes.append((f'{added:.0f}%', f'of the revenue added since {p0} became {label}, against a margin of {before:.0f}% then'))
    for name, a, b in (('gross margin', g0 / r0 * 100, g1 / r1 * 100), (f'other costs, net, of revenue', (g0 - s0) / r0 * 100, (g1 - s1) / r1 * 100)):
        change = b - a
        if abs(change) >= 0.5:
            notes.append((f"{'+' if change > 0 else '–'}{abs(change):.0f} pts" if abs(change) >= 1 else f'{change:+.1f} pts', f'{name}, from {a:.0f}% to {b:.0f}%'))
    return {'cost': cost, **({'notes': {'heading': 'What the record shows', 'items': notes[:3]}} if notes else {})}


# ---- the slides of a page -------------------------------------------------------------------------------------------------------------------------

def base_of(number, page, ctx):
    lede = (page.get('lede') or page.get('headline') or '').strip()
    title = re.sub(r'\b(The |the )?TTM \(ending ([^)]+)\)', lambda m: f"{'The' if m.group(1) == 'The ' else 'the'} twelve months to {m.group(2)}",
                   lede or page.get('title') or '')  # never "the the" (D103)
    return {'page': number, 'topic': (page.get('title') if lede else page.get('section')) or '', 'title': title.rstrip('.'), 'logo': ctx['logo']}


# Which modules each exhibit design holds beside its exhibits; a page with more than that keeps its text on its own slide.
def _holds(group, m, pictures):
    if group == 'panels' and m['stats']:  # the page's figures over its charts
        return len(m['stats']) <= 4 and 1 <= len(m['cards']) <= 3 and not any(m[k] for k in ('paragraphs', 'steps', 'table', 'chart', 'timeline'))
    extra = m['stats'] or m['table'] or m['chart'] or m['timeline'] or m['takeaway'] and group == 'channels'
    if extra or (m['paragraphs'] and not (group == 'channels' and m['steps'])):
        return False
    cards = len(m['cards'])
    if group == 'channels':
        return bool(m['steps']) and not cards and len(m['paragraphs']) <= 1 or not m['steps'] and 2 <= cards <= 3
    if m['steps']:
        return False
    return {'mix': 2 <= cards <= 5, 'market': cards <= 2, 'operations': cards <= 3, 'panels': 1 <= cards <= 4}[group]


def slides_for(number, page, ctx, spread=True):
    """[(design, content, elements, problems)] of one page. With `spread`, what does not fit one slide goes on over the next ones."""
    slides = _slides(number, page, ctx)
    return [part for slide in slides for part in _spread(slide, ctx)] if spread else slides


MOST_PARTS = 6


def _sentences(text):
    return [t for t in re.split(r'(?<=[.!?])\s+', text) if t]


def _units(points):
    """The points with a long untitled text cut between sentences, so it can run over two slides."""
    units = []
    for point in points:
        if point['title'] or len(point['text']) < 700:
            units.append(point)
            continue
        line = ''
        for sentence in _sentences(point['text']):
            if line and len(line) + len(sentence) > 520:
                units.append({'title': '', 'text': line})
                line = ''
            line = f'{line} {sentence}'.strip()
        units.append({'title': '', 'text': line})
    return units


def _spread(slide, ctx):
    """The slide, or as many as its rows or points need when they do not fit one at a readable size."""
    design, content, _elements, problems = slide
    key = 'rows' if design in ('ledger', 'schedule') else 'points' if content.get('points') else None
    if not problems or not key:
        return [slide]
    units = content['rows'] if key == 'rows' else _units(content['points'])
    before = (ctx['previous'], ctx['side'])
    for parts in range(2, min(len(units), MOST_PARTS) + 1):
        ctx['previous'], ctx['side'] = before
        size, extra = divmod(len(units), parts)
        made, start = [], 0
        for n in range(parts):
            count = size + (1 if n < extra else 0)
            some, start = units[start:start + count], start + count
            title = content['title'] + (' (continued)' if n else '')
            if key == 'rows':
                strong = {'strong': [i - (start - count) for i in content['strong'] if start - count <= i < start]} if content.get('strong') else {}
                options = [(design, {**content, 'title': title, 'rows': some, **strong, 'takeaway': content.get('takeaway') if n == parts - 1 else None})]
            else:
                options = [(design, {**content, 'title': title, 'points': some})] if not n else []  # what the design shows beside its text stays on the first
                plain = {k: v for k, v in content.items() if k in ('page', 'topic', 'logo')} | {'title': title, 'points': some, 'takeaway': content.get('takeaway') if n == parts - 1 else None}
                options += [('columns', plain), ('rows', plain)] if all(p['title'] for p in some) else [('columns', plain)]
            made.append(_choose(options, ctx))
        if not any(p[3] for p in made):
            return made
    ctx['previous'], ctx['side'] = before
    return [slide]


def _slides(number, page, ctx):
    from .financial_pages import KEYS

    base = base_of(number, page, ctx)
    if page.get('key') in KEYS:
        return [_choose(financial_designs(page, ctx, base) or _plain(page, base), ctx)]
    m = _modules(page.get('body') or '')
    blocks = {b['role']: b for b in page.get('blocks') or [] if b['type'] == 'exhibit'}
    pictures = ctx['pictures'].get(number) or []
    groups, left = [], dict(blocks)
    local = 'sites' in blocks and nearby(blocks['sites'])
    for group, roles in GROUPS:
        mine = {r: left[r] for r in roles if r in left and not (group == 'operations' and local and r in ('sites', 'capacity', 'team'))}
        if group == 'panels' and not local:
            mine = {r: b for r, b in mine.items() if r not in ('sites', 'capacity')}
        if group in mine or group in ('panels', 'market') and mine or group == 'operations' and any(r in mine for r in ('sites', 'cycle')):
            groups.append((group, mine))
            for r in mine:
                left.pop(r)
    intro, own = ' '.join(m['paragraphs']), [b for b in page.get('blocks') or [] if b['type'] in ('table', 'chart')]
    if own and intro and len(intro) <= 320 and not any(m[k] for k in ('cards', 'stats', 'steps', 'table', 'takeaway', 'timeline', 'chart')):
        # a line of text about the broker's own table belongs on the table's slide, not on one of its own
        if len(intro) <= 110 and not (own[0].get('title') or page.get('lede') or page.get('headline')):
            base, intro = {**base, 'title': intro.rstrip('.'), 'topic': page.get('title') or base['topic']}, ''
        m = {**m, 'paragraphs': []}
    else:
        intro = ''
    slides = []
    written = any(m[k] for k in ('paragraphs', 'cards', 'stats', 'steps', 'table', 'takeaway', 'timeline', 'chart'))
    if groups and written and len(groups) == 1 and _holds(groups[0][0], m, pictures):
        found = exhibit_designs(*groups[0], ctx, base, m)
        chosen = _choose(found, ctx, strict=True) if found else None
        if chosen:
            return [chosen]
    if page.get('key') == 'executive-summary' and (m['paragraphs'] or m['cards']):
        slides.append(_choose([('executive', executive_content(m, ctx, base))] + text_designs(page, m, ctx, base), ctx))
    elif page.get('key', '').startswith('investment-highlights') and m['cards']:
        slides.append(_choose(reasons_designs(m, ctx, base), ctx))
    elif written:
        slides.append(_choose(text_designs(page, m, ctx, base) or _plain(page, base), ctx))
    for group, mine in groups:
        title = exhibit_title(group, mine, ctx) if written else base['title']
        # the pictures of a page stand with its exhibits only when its text has not used them
        found = exhibit_designs(group, mine, ctx, {**base, 'title': title or base['title'], 'topic': page.get('title') or base['topic']})
        if found:
            slides.append(_choose(found, ctx))
    slides += _other_blocks(page, base, ctx, intro)
    return slides or [_choose(_plain(page, base), ctx)]


def _modules(body):
    """A page's text by its parts; the bullets of a draft are one point each."""
    return from_text(re.sub(r'(?m)^\s*•\s*', '\n', body) if re.match(r'\s*•', body) else body)


def _plain(page, base):
    text = [{'title': '', 'text': p} for p in _modules(page.get('body') or '')['paragraphs']] or [{'title': '', 'text': page.get('body') or ''}]
    return [('columns', {**base, 'points': text})]


def _other_blocks(page, base, ctx, intro=''):
    """The page's own tables and charts (a broker's), one slide each, the first with the page's line of text under it."""
    from .pptx_builder import _number_format as form

    slides = []
    for block in page.get('blocks') or []:
        title = block.get('title') or base['title']
        if block['type'] == 'table':
            slides.append(_choose([('schedule', {**base, 'title': title, 'topic': page.get('title') or '', 'columns': block['columns'], 'rows': block['rows'], 'source': intro})], ctx))
        elif block['type'] == 'chart' and len(block['series']) == 1 and block['chartType'] != 'waterfall':
            items = [(c, v) for c, v in zip(block['categories'], block['series'][0]['values']) if v is not None]
            slides.append(_choose([('exhibit', {**base, 'title': title, 'topic': page.get('title') or '', 'chart': {'heading': block['series'][0]['name'], 'unit': '', 'source': intro, 'items': items, 'format': form(block)}})], ctx))
        elif block['type'] == 'chart':
            slides.append(_choose([('pair', {**base, 'title': title, 'topic': page.get('title') or '', 'source': intro, 'charts': [
                {'heading': title, 'unit': '', 'categories': block['categories'], 'series': block['series'], 'format': form(block)}]})], ctx))
        elif block['type'] == 'kpis':
            slides.append(_choose([('metrics', {**base, 'title': title, 'figures': [(i['value'], i['label'], i.get('note', '')) for i in block['items']], 'points': []})], ctx))
        elif block['type'] in ('text', 'bullets'):
            items = [block['text']] if block['type'] == 'text' else block['items']
            slides.append(_choose([('columns', {**base, 'title': title, 'points': [{'title': '', 'text': t} for t in items]})], ctx))
        intro = '' if block['type'] in ('table', 'chart') else intro
    return slides


def executive_content(m, ctx, base):
    thesis = [{'title': c['title'], 'text': c['text']} for c in m['cards']] or [{'title': '', 'text': p} for p in m['paragraphs']]
    intro = m['paragraphs'][0] if m['cards'] and m['paragraphs'] else ''
    if m['takeaway'] and not intro:
        thesis.append({'title': m['takeaway'].get('label', ''), 'text': m['takeaway']['text']})
    content = {**base, 'thesis': thesis, 'intro': intro, 'figures': _figures(m), 'facts': ctx['facts'][:4]}
    if ctx['record']:
        content['record'] = {**record_content(ctx, 'Reported: revenue and gross profit, unaudited. Adjusted: SDE.', rows=('Gross margin', ctx['record']['sdeLabel'])), 'heading': 'Revenue and earnings'}
    return content


LEADING_DESIGNS = {'panels', 'executive', 'highlights', 'performance', 'drivers', 'bridge', 'roadmap', 'portfolio', 'operations', 'model', 'market', 'media', 'schedule', 'photo'}


def _choose(found, ctx, strict=False):
    """The first design that holds its content and is not the one before it; else the first that holds it; else, unless `strict`,
    the one with the fewest problems, which are then reported."""
    tried = []
    for design, content in found:
        if design == 'statement_text':
            design, content = 'columns', content
        side = 'right' if ctx['side'] == 'left' else 'left'
        content = {**content, 'side': side}
        elements = comp.DESIGNS[design](content)
        tried.append((design, content, elements, comp.problems(elements)))
    good = [t for t in tried if not t[3]]
    if not good and strict:
        return None
    if good and good[0][0] in LEADING_DESIGNS:  # drawn for exactly this content: variety does not outrank it
        good = good[:1]
    fresh = [t for t in good if t[0] != ctx['previous']]
    varied = [t for t in fresh if comp.KINDS.get(t[0]) != comp.KINDS.get(ctx['previous'])]
    chosen = (varied or fresh or good or sorted(tried, key=lambda t: len(t[3])))[0]
    ctx['previous'], ctx['side'] = chosen[0], chosen[1]['side']
    ctx['used'] |= {e['picture'] for e in chosen[2] if e['role'] == 'photo'}
    return chosen
