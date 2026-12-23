"""The market page's figures (D91): published sales, shares, changes and survey answers as rows a table can hold.

A research finding may state one comparable figure in a fixed form, written by the market research (deals.auto_research) or typed
by the broker:

    Quaker: sales $1.0 billion, change -10.9% (US hot cereal, 52 weeks to June 15, 2025; Circana)
    Adults trying to eat protein, 2025: 70% (US adults; IFIC Food & Health Survey)

The words in brackets are the basis (what is measured, where and when) and the source. Rows go into one table only when both
are the same words: figures of different periods, definitions or sources are never set side by side. Only findings the broker
has verified are used. Nothing here is estimated; a share is worked out only from the sales shown."""
import re

from . import datasets

AMOUNT = r'(?:US)?\$\s?(\d[\d,]*(?:\.\d+)?)\s?(billion|million|bn|m|b)\b'
STATEMENT = re.compile(r'^(?P<name>[^:]{2,70}): (?P<body>[^()]+?) \((?P<basis>[^;()]{3,160}); (?P<source>[^()]{2,120})\)\.?$')
SALES = re.compile(rf'\bsales {AMOUNT}', re.I)
SHARE = re.compile(r'\bshare (\d+(?:\.\d+)?)\s?%', re.I)
CHANGE = re.compile(r'\bchange ([+\-−–]?\d+(?:\.\d+)?)\s?%', re.I)
PERCENT = re.compile(r'^(\d+(?:\.\d+)?)\s?%$')
SCALE = {'billion': 1e9, 'bn': 1e9, 'b': 1e9, 'million': 1e6, 'm': 1e6}
YEAR = re.compile(r',?\s*\b((?:19|20)\d\d)$')
WHOLE = re.compile(r'\b(?:category|total|market|industry|all brands)\b', re.I)
TOPICS = ('market', 'industry', 'customers')
MOST_ROWS = 7


def money_words(value):
    unit, name = (1e9, 'billion') if value >= 1e9 else (1e6, 'million')
    return f"${f'{value / unit:.2f}'.rstrip('0').rstrip('.')} {name}"


def statement(name, basis, source, sales=None, share=None, change=None, percent=None):
    """One comparable figure in the form parse() reads."""
    parts = [f'{percent:g}%'] if percent is not None else []
    parts += [f'sales {money_words(sales)}'] if sales is not None else []
    parts += [f'share {share:g}%'] if share is not None else []
    parts += [f'change {change:+g}%'] if change is not None else []
    clean = lambda t: re.sub(r'\s+,', ',', ' '.join(re.sub(r'[()]', ' ', re.sub(r'\s*;\s*', ', ', str(t))).split())).strip(' .,')  # noqa: E731 - the brackets and the semicolon are the form's own
    name = re.sub(r'\s*\([^)]*\)', '', str(name))  # what a source adds in brackets is no part of a name
    return f"{clean(name).replace(':', '')}: {', '.join(parts)} ({clean(basis)}; {clean(source)})"


def parse(text):
    """{'name', 'basis', 'source', 'sales'?, 'share'?, 'change'?, 'percent'?} of a finding in that form, or None."""
    match = STATEMENT.match(' '.join(str(text or '').split()))
    if not match:
        return None
    body, row = match['body'].strip(), {k: match[k].strip() for k in ('name', 'basis', 'source')}
    percent = PERCENT.match(body)
    if percent:
        return {**row, 'percent': float(percent.group(1))}
    sales, share, change = SALES.search(body), SHARE.search(body), CHANGE.search(body)
    if sales:
        row['sales'] = float(sales.group(1).replace(',', '')) * SCALE[sales.group(2).lower()]
    if share:
        row['share'] = float(share.group(1))
    if change:
        row['change'] = float(re.sub('[−–]', '-', change.group(1)))
    return row if len(row) > 3 else None


def _groups(items):
    """{(basis, source): [row]} in the order found."""
    groups = {}
    for item in items:
        row = parse(item.statement)
        if row:
            groups.setdefault((row['basis'].lower(), row['source'].lower()), []).append(row)
    return groups


def _peers(rows):
    """The rows as a table of sales, share and change, the whole category first; None when they cannot be compared."""
    rows = [r for r in rows if 'sales' in r]
    if len(rows) < 2:
        return None
    whole = max((r for r in rows if WHOLE.search(r['name'])), key=lambda r: r['sales'], default=None)
    if whole and any(r['sales'] > whole['sales'] for r in rows):
        whole = None
    worked, out = False, []
    for r in sorted(rows, key=lambda r: (r is not whole, -r['sales']))[:MOST_ROWS]:
        row = {'name': r['name'], 'sales': r['sales'], **({'change': r['change']} if 'change' in r else {})}
        if r is whole:
            row.update(share=100, whole=True)
        elif 'share' in r:
            row['share'] = r['share']
        elif whole:
            row['share'], worked = round(r['sales'] / whole['sales'] * 100), True
        out.append(row)
    return out, worked


def market_of(deal):
    """{'market', 'demand', 'awareness', 'sizes'}: the exhibits the verified findings support."""
    groups = _groups(deal.research_items.filter(verified_at__isnull=False, topic__in=TOPICS).order_by('created_at'))
    found = {}

    def add(role, title, data, basis, source, note=''):
        block = datasets.block(role, title, data, ' '.join(p for p in (f'{source}: {basis}.', note) if p))
        found.setdefault(role, {**block, 'source': 'research'})
    ranked = sorted(((basis, rows) for basis, rows in groups.items() if _peers(rows)), key=lambda g: -len(g[1]))
    for _key, rows in ranked[:1]:
        table, worked = _peers(rows)
        basis, source = rows[0]['basis'], rows[0]['source']
        unit = ', '.join(['sales'] + (['share'] if any('share' in r for r in table) else []) + (['change'] if any('change' in r for r in table) else []))
        add('market', basis.split(',')[0][:1].upper() + basis.split(',')[0][1:], {'rows': table, 'basis': f'{basis}. {source}.', 'unit': unit}, basis, source,
            'Calculated: shares, from the sales shown.' if worked else '')
    used = {key for key, _rows in ranked[:1]}
    for key, rows in groups.items():
        basis, source = rows[0]['basis'], rows[0]['source']
        shares = [r for r in rows if 'percent' in r]
        years = [(YEAR.search(r['name']), r) for r in shares]
        if len(shares) >= 2 and all(m for m, _r in years):
            what = {YEAR.sub('', r['name']).lower() for _m, r in years}
            if len(what) == 1:
                add('demand', YEAR.sub('', shares[0]['name']), {'unit': f'% of {basis.split(",")[0]}', 'items': [{'label': m.group(1), 'value': r['percent']} for m, r in sorted(years, key=lambda y: y[0].group(1))][-6:]}, basis, source)
                continue
        if 2 <= len(shares):
            add('awareness', 'What consumers say', {'unit': f'% of {basis.split(",")[0]}', 'items': [{'label': r['name'], 'value': r['percent']} for r in shares[:4]]}, basis, source)
            continue
        single = [r for r in rows if 'sales' in r]
        if single and key not in used:
            row = single[0]
            size = {'label': row['name'], 'value': row['sales'], 'basis': f'{basis}; {source}', **({'change': row['change']} if 'change' in row else {})}
            if 'sizes' in found:
                if len(found['sizes']['data']['items']) < 3:
                    found['sizes']['data']['items'].append(datasets.canonical(size))
            else:
                found['sizes'] = {**datasets.block('sizes', 'Published market sizes', {'items': [size]}, 'Each figure has its own source and period, so they are not added up or ranked.'), 'source': 'research'}
    return found
