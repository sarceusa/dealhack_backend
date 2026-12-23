"""The figures behind the CIM's exhibits (D90), as data: which channels sell what at which margin, what a customer is worth,
where the sites are and how full, how long stock and suppliers take. Text says these things in passing; an exhibit needs them
as numbers.

Every finder reads the seller's answers by rule and returns one exhibit block, or None: a figure is used only when it is
written in an answer, and nothing is filled in. What is worked out from them (a channel's gross profit, a ratio, days of
stock) is worked out here, and the block's note says so. Channel margins that do not agree with the approved gross profit are
left out: two versions of a figure never reach a buyer.

A block: {'type': 'exhibit', 'role', 'source': 'interview', 'title', 'note', 'data'}. The roles and the shape of their data are
in ROLES; collateral.blocks checks a block with check(). The AI planner of the next phase fills the same blocks."""
import re

from .facts import facts_of

NUMBER = r'\d[\d,]*(?:\.\d+)?'
WORDS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'twelve': 12,
         'fourteen': 14, 'eighteen': 18, 'twenty': 20, 'thirty': 30, 'sixty': 60, 'ninety': 90}
MANAGEMENT = 'Management figures, unaudited.'
CALCULATED = ('revenue', 'profit', 'profitShare', 'ratio')  # worked out here, never stated by the seller
TOLERANCE = 0.02  # how far a calculated total may be from the approved one


# ---- the shape of each role's data ------------------------------------------------------------------------------------

def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _rows(data, key, required, optional=(), least=1, most=8):
    rows = data.get(key)
    if not isinstance(rows, list) or not least <= len(rows) <= most:
        return f'needs {least} to {most} {key}'
    for row in rows:
        if not isinstance(row, dict):
            return f'each of its {key} must name its values'
        for name, kind in {**dict(required), **{n: k for n, k in optional if row.get(n) is not None}}.items():
            value = row.get(name)
            if kind is str and not (isinstance(value, str) and value.strip()) or kind is float and not _is_number(value):
                return f'"{name}" must be {"text" if kind is str else "a number"} in each of its {key}'
    return None


def _share(value):
    return _is_number(value) and 0 <= value <= 100


def _whole(data, key, name):
    """Parts of a whole: their shares add up to about 100%."""
    total = sum(row[name] for row in data[key])
    return None if 95 <= total <= 105 and all(_share(row[name]) for row in data[key]) else f'needs shares that add up to 100% (they add up to {total:g}%)'


def _ordered(data):
    return None if all(0 <= i['low'] <= i['high'] for i in data['items']) else 'needs each step to end after it starts'


ROLES = {
    # revenue, margin, profit and profitShare only when the margins agree with the approved accounts
    'channels': lambda d: _rows(d, 'rows', [('name', str), ('share', float)], [('margin', float), ('revenue', float), ('profit', float), ('profitShare', float)], 2, 6) or _whole(d, 'rows', 'share'),
    'worth': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 4) or (None if _is_number(d.get('ratio')) else 'needs its ratio'),
    'mix': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 10) or _whole(d, 'items', 'value'),
    'sites': lambda d: _rows(d, 'items', [('place', str), ('area', float)], [('state', str)], 1, 6),
    'capacity': lambda d: None if _share(d.get('used')) else 'needs the share in use, 0 to 100',
    'supplier': lambda d: None if _share(d.get('share')) else 'needs the largest supplier\'s share, 0 to 100',
    'cycle': lambda d: _rows(d, 'items', [('label', str), ('low', float), ('high', float)], (), 2, 5) or _ordered(d),
    'media': lambda d: _rows(d, 'rows', [('name', str), ('spend', float), ('return', float)], (), 2, 6),
    'recurring': lambda d: None if _share(d.get('share')) else 'needs a share, 0 to 100',
    # one source, one period, one definition for every row; the company's own growth and the buyers are kept apart from them
    'market': lambda d: _rows(d, 'rows', [('name', str), ('sales', float)], [('share', float), ('change', float)], 2, 7)
        or (None if d.get('basis') else 'needs the basis its rows share (source, period, definition)'),
    'demand': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 6),
    'awareness': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 4),
    'sizes': lambda d: _rows(d, 'items', [('label', str), ('value', float), ('basis', str)], [('change', float)], 1, 3),
    'retention': lambda d: None if _share(d.get('churn')) and 0 < d['churn'] <= 40 else 'needs the share of subscribers lost each month',
    'concentration': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 1, 4) or (None if all(_share(i['value']) for i in d['items']) else 'needs shares, 0 to 100'),
    'team': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 8),
    'split': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 8) or _whole(d, 'items', 'value'),
    'split2': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 8) or _whole(d, 'items', 'value'),
    # proposed by the content plan, each from one fact (collateral.content_plan)
    'parts': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 8) or _whole(d, 'items', 'value'),
    'bars': lambda d: _rows(d, 'items', [('label', str), ('value', float)], (), 2, 8),
    'history': lambda d: _rows(d, 'items', [('when', str), ('text', str)], (), 3, 7),
}


def check(role, data):
    """Why an exhibit's data cannot be used, or None."""
    if role not in ROLES:
        return f'role must be one of {", ".join(ROLES)}'
    if not isinstance(data, dict):
        return 'data must be an object'
    return ROLES[role](data)


def _clean(value, depth=0):
    if depth > 4:
        return None
    if isinstance(value, dict):
        return {str(k)[:40]: _clean(v, depth + 1) for k, v in list(value.items())[:20] if v is not None}
    if isinstance(value, (list, tuple)):
        return [_clean(v, depth + 1) for v in value[:12]]
    if isinstance(value, bool) or _is_number(value):
        return value
    return ' '.join(str(value).split())[:160]


def canonical(data):
    """The data as stored: known depth and lengths, nothing else."""
    return _clean(data)


def lines(block):
    """The exhibit in words, for the reviewers, the manifest and the old text views."""
    data, found = block.get('data') or {}, [block['title']] if block.get('title') else []
    for row in data.get('rows') or data.get('items') or []:
        name = row.get('name') or row.get('label') or row.get('place') or row.get('when') or ''
        found.append(f"{name}: " + ', '.join((f'{k} ' if k not in ('value', 'text') else '') + _plain(v) for k, v in row.items() if k not in ('name', 'label', 'place', 'when')))
    found += [f'{k}: {_plain(v)}' for k, v in data.items() if k not in ('rows', 'items')]
    return found + ([block['note']] if block.get('note') else [])


def _plain(value):
    return f'{value:,.1f}'.rstrip('0').rstrip('.') if isinstance(value, float) else f'{value:,}' if isinstance(value, int) else str(value)


def block(role, title, data, note=MANAGEMENT):
    return {'type': 'exhibit', 'role': role, 'source': 'interview', 'title': title, 'note': note, 'data': canonical(data)}


# ---- reading answers ----------------------------------------------------------------------------------------------------

def _number(text):
    return float(text.replace(',', ''))


def _neat(value):
    return int(value) if float(value) == int(value) else round(value, 1)


def _name(text):
    text = re.sub(r'^(?:and|with|from|the|about|approximately)\s+', '', ' '.join(text.split()), flags=re.I).strip(' ,;:-')
    return text[:1].upper() + text[1:]


# A mix names things; a clause ("margins are 40%") is not a part of one.
CLAUSE = re.compile(r'\b(?:is|are|was|were|grew|rose|fell|increased|decreased|reached|margins?|growth|utili[sz]ation|up|down)\b', re.I)
PIECE = re.compile(rf'^(?P<label>[A-Za-z][^%:]*?)\s+(?P<value>{NUMBER})\s?%')


def shares(text):
    """[(name, share)] of a mix the text gives, when its parts add up to about 100%; otherwise []."""
    body = text.split(':', 1)[1] if ':' in text.split('%', 1)[0] else text
    found = []
    parts = re.split(r'[,;]\s*(?:and\s+)?', re.split(r'(?<=\d%)\.\s|;\s*[A-Z]', body)[0])
    # "60% store and 40% shops" is two parts; "Amazon and other marketplaces 8%" is one
    parts = [piece for part in parts for piece in re.split(r'(?<=%)\s+and\s+', part)]
    for piece in parts:
        match = PIECE.match(re.sub(r'^and\s+', '', piece.strip()))
        if match and len(match.group('label').split()) <= 6 and not CLAUSE.search(match.group('label')):
            found.append((_name(match.group('label')), _number(match.group('value'))))
    return found if len(found) >= 2 and 95 <= sum(v for _n, v in found) <= 105 else []


KINDS = (('marketplace', re.compile(r'amazon|marketplace|ebay|etsy', re.I)), ('direct', re.compile(r'direct|dtc|d2c|website|own (?:site|store)|subscription|shopify|online store', re.I)),
         ('retail', re.compile(r'retail|wholesale|grocer|shop|store|distributor', re.I)))
MIX_QUESTION = re.compile(r'(?:sales|revenue|net sales)[^.%]{0,40}\bmix\b|\bmix\b[^.%]{0,40}(?:sales|revenue)|sales channel|channel mix', re.I)


def kind_of(name):
    return next((kind for kind, pattern in KINDS if pattern.search(name)), name.lower())


def channels(answers, record=None):
    """Revenue by channel, with each channel's gross profit when its margin is known and the total agrees with the accounts."""
    mix = period = None
    for a in answers:
        if MIX_QUESTION.search(f"{a['question']} {a['answer']}"):
            found = shares(a['answer'])
            if found and len({kind_of(n) for n, _v in found}) == len(found) and any(kind_of(n) in ('direct', 'retail', 'marketplace') for n, _v in found):
                mix = found
                year = re.search(r'\b(?:FY\s?)?(20\d\d)\b', a['answer'])
                period = year.group(1) if year else None
                break
    if not mix:
        return None
    rows = [{'name': n, 'share': _neat(v)} for n, v in mix]
    note = MANAGEMENT
    margins = {}
    for a in answers:
        if re.search(r'gross margin', a['answer'], re.I) and len(re.findall(r'%', a['answer'])) >= len(mix):
            text = a['answer'].split(':', 1)[-1]
            for piece in re.split(r'[,;]\s*(?:and\s+)?|\s+and\s+(?=[^%]*%)', text):
                match = PIECE.match(re.sub(r'^and\s+', '', piece.strip()))
                if match and not re.search(r'weighted|blended|average|total', match.group('label'), re.I):
                    margins.setdefault(kind_of(match.group('label')), _number(match.group('value')))
    if all(kind_of(r['name']) in margins for r in rows):
        worked, note = _with_profits([{**r, 'margin': _neat(margins[kind_of(r['name'])])} for r in rows], period, record)
        rows = worked or rows
    return block('channels', _channels_title(rows), {'rows': rows, **({'period': period} if period else {})}, note)


def _channels_title(rows):
    return 'Revenue and gross profit by channel' if 'profit' in rows[0] else 'Revenue by channel'


def _with_profits(rows, period, record):
    """(rows with each channel's revenue and gross profit, note) when their total agrees with the approved accounts of the period;
    otherwise (None, the note of a mix alone)."""
    periods = (record or {}).get('periods', [])
    index = periods.index(period) if period in periods else None
    revenue, gross = (record['revenue'][index], record['grossProfit'][index]) if index is not None else (None, None)
    if revenue and gross and all(r.get('margin') is not None for r in rows):
        profits = [revenue * r['share'] / 100 * r['margin'] / 100 for r in rows]
        if abs(sum(profits) - gross) <= TOLERANCE * abs(gross):
            return [{**row, 'revenue': round(revenue * row['share'] / 100), 'profit': round(profit), 'profitShare': round(profit / sum(profits) * 100, 1)}
                    for row, profit in zip(rows, profits)], \
                f'Management: mix and margins. Calculated: dollar figures; their total agrees with the reported gross profit for {period}.'
    return None, MANAGEMENT


def refresh(found, record):
    """(the exhibit with what is worked out from its figures worked out again, a problem or None). A broker's correction or a new
    approved review changes the figures under a calculation; the calculation is never kept from before."""
    data = found['data']
    if found['role'] == 'worth':
        first, last = data['items'][0]['value'], data['items'][-1]['value']
        return {**found, 'data': {**data, 'ratio': round(first / last, 1) if last else 0}}, None
    if found['role'] != 'channels':
        return found, None
    plain = [{k: v for k, v in row.items() if k not in ('revenue', 'profit', 'profitShare')} for row in data['rows']]
    worked, note = _with_profits(plain, data.get('period'), record)
    title = _channels_title(worked or plain) if found.get('title') in ('Revenue and gross profit by channel', 'Revenue by channel') else found.get('title', '')
    problem = None
    if not worked and all(r.get('margin') is not None for r in plain):
        problem = (f"the channel margins do not add up to the approved gross profit{' for ' + str(data['period']) if data.get('period') else ''}, so the page shows revenue by channel without them. "
                   'Correct the shares or margins in the page editor.')
    return {**found, 'title': title, 'note': note, 'data': canonical({**data, 'rows': worked or plain})}, problem


def worked_out(pages):
    """The deck's own arithmetic in words, so a page may say what an exhibit shows: a channel's share of gross profit, the open
    part of capacity, what a customer returns, the exhibits' published figures."""
    found = []
    for page in pages:
        for b in page.get('blocks') or []:
            if b.get('type') != 'exhibit':
                continue
            data, role = b.get('data') or {}, b['role']
            found += lines(b)
            if role == 'channels':
                found += [f"{r['name']}: {r['profitShare']:.0f}% of gross profit" for r in data['rows'] if 'profitShare' in r]
            elif role == 'capacity':
                found.append(f"Open capacity: {_neat(100 - data['used'])}%")
            elif role == 'worth':
                found.append(f"{data['ratio']:g} times; {data['ratio']:g}x")
    record = record_of(pages)
    if record:
        for key in ('revenue', 'grossProfit', 'sde', 'ebitda'):
            known = [v for v in record[key] if v]
            if len(known) >= 2 and known[0] > 0 and known[-1] > 0:
                found.append(f'{key}: {known[-1] / known[0]:.1f} times; {known[-1] / known[0]:.1f}x')
        for step in drivers(record) or []:
            found.append(f"{step['label']}: {step['how']} {abs(step['value']) / 1e6:.1f} million; ${abs(step['value']) / 1e6:.1f}M")
    return found


def refreshed(pages, record):
    """(pages, [(page number, problem)]) with every exhibit worked out again."""
    out, problems = [], []
    for number, page in enumerate(pages, start=1):
        blocks = []
        for b in page.get('blocks') or []:
            if b.get('type') == 'exhibit':
                b, problem = refresh(b, record)
                problems += [(number, problem)] if problem else []
            blocks.append(b)
        out.append({**page, 'blocks': blocks} if blocks else page)
    return out, problems


MONEY = re.compile(rf'\$\s?({NUMBER})(?!\s?(?:million|m\b|k\b|billion))', re.I)


def _money_answer(answers, pattern):
    for a in answers:  # beside its name: "Lifetime value is $212,000 against a customer acquisition cost of $31,000"
        near = re.search(rf'(?:{pattern.pattern})[^$.;]{{0,30}}\$\s?({NUMBER})(?!\s?(?:million|m\b|k\b|billion))', a['answer'], re.I)
        if near:
            return _number(near.group(1))
    for a in answers:
        if pattern.search(a['question']):
            match = MONEY.search(a['answer'])
            if match:
                return _number(match.group(1))
    return None


def worth(answers):
    """What a customer brings against what it costs to win one."""
    value = _money_answer(answers, re.compile(r'life ?time value|\bLTV\b', re.I))
    cost = _money_answer(answers, re.compile(r'acquisition cost|\bCAC\b', re.I))
    order = _money_answer(answers, re.compile(r'average order', re.I))
    if not value or not cost or value <= cost:
        return None
    items = [{'label': 'Lifetime value', 'value': value}] + ([{'label': 'Average order', 'value': order}] if order else []) + [{'label': 'Cost to acquire', 'value': cost}]
    return block('worth', 'What a customer is worth', {'items': items, 'ratio': round(value / cost, 1)}, 'Management: values and cost. Calculated: ratio.')


PRODUCTS = re.compile(r'top selling|best[- ]sell|sales by (?:product|sku|scent|flavou?r|plan|service)|percentage of sales do they', re.I)


def mix(answers):
    """The best-selling products and their share of sales."""
    for a in answers:
        if PRODUCTS.search(a['question']):
            found = shares(a['answer'])
            if found:
                return block('mix', 'Share of sales by product', {'items': [{'label': n, 'value': _neat(v)} for n, v in found],
                                                                 'unit': '% of units' if re.search(r'unit sales|units', a['answer'], re.I) else '% of sales'})
    return None


STATES = {'Alabama': 'AL', 'Alaska': 'AK', 'Arizona': 'AZ', 'Arkansas': 'AR', 'California': 'CA', 'Colorado': 'CO', 'Connecticut': 'CT', 'Delaware': 'DE', 'Florida': 'FL',
          'Georgia': 'GA', 'Hawaii': 'HI', 'Idaho': 'ID', 'Illinois': 'IL', 'Indiana': 'IN', 'Iowa': 'IA', 'Kansas': 'KS', 'Kentucky': 'KY', 'Louisiana': 'LA', 'Maine': 'ME',
          'Maryland': 'MD', 'Massachusetts': 'MA', 'Michigan': 'MI', 'Minnesota': 'MN', 'Mississippi': 'MS', 'Missouri': 'MO', 'Montana': 'MT', 'Nebraska': 'NE', 'Nevada': 'NV',
          'New Hampshire': 'NH', 'New Jersey': 'NJ', 'New Mexico': 'NM', 'New York': 'NY', 'North Carolina': 'NC', 'North Dakota': 'ND', 'Ohio': 'OH', 'Oklahoma': 'OK',
          'Oregon': 'OR', 'Pennsylvania': 'PA', 'Rhode Island': 'RI', 'South Carolina': 'SC', 'South Dakota': 'SD', 'Tennessee': 'TN', 'Texas': 'TX', 'Utah': 'UT', 'Vermont': 'VT',
          'Virginia': 'VA', 'Washington': 'WA', 'West Virginia': 'WV', 'Wisconsin': 'WI', 'Wyoming': 'WY'}
BY_CODE = {code: name for name, code in STATES.items()}
# Cities large enough that a name alone says the state.
CITIES = {'Phoenix': 'AZ', 'Tucson': 'AZ', 'Los Angeles': 'CA', 'San Diego': 'CA', 'San Francisco': 'CA', 'San Jose': 'CA', 'Sacramento': 'CA', 'Denver': 'CO', 'Miami': 'FL', 'Tampa': 'FL',
          'Orlando': 'FL', 'Jacksonville': 'FL', 'Atlanta': 'GA', 'Chicago': 'IL', 'Indianapolis': 'IN', 'Louisville': 'KY', 'New Orleans': 'LA', 'Boston': 'MA', 'Baltimore': 'MD',
          'Detroit': 'MI', 'Minneapolis': 'MN', 'St. Louis': 'MO', 'Charlotte': 'NC', 'Raleigh': 'NC', 'Omaha': 'NE', 'Newark': 'NJ', 'Albuquerque': 'NM', 'Las Vegas': 'NV', 'Reno': 'NV',
          'New York': 'NY', 'Brooklyn': 'NY', 'Buffalo': 'NY', 'Cincinnati': 'OH', 'Cleveland': 'OH', 'Oklahoma City': 'OK', 'Philadelphia': 'PA', 'Pittsburgh': 'PA', 'Nashville': 'TN',
          'Memphis': 'TN', 'Austin': 'TX', 'Dallas': 'TX', 'Houston': 'TX', 'San Antonio': 'TX', 'Salt Lake City': 'UT', 'Seattle': 'WA', 'Milwaukee': 'WI'}
AREA = re.compile(rf'({NUMBER})[\s-]*(?:sq(?:uare)?\.?[\s-]*(?:ft|feet|foot)\.?|sf\b)', re.I)
PLACE_AFTER = re.compile(r'^[\s,]*(?:\w+ ){0,3}?(?:in|at)\s+((?:[A-Z][\w.\'-]+)(?:\s[A-Z][\w.\'-]+){0,3}(?:,\s*(?:[A-Z]{2}\b|[A-Z][a-z]+(?:\s[A-Z][a-z]+)?))?)')
PLACE_BEFORE = re.compile(r'^[\s,]*((?:[A-Z][\w.\'-]+)(?:\s[A-Z][\w.\'-]+){0,2})\s+(?:facility|plant|warehouse|workshop|office|site|building|factory|clinic|studio)')


def _place(text):
    """(place with its state's name, state code) of a place's name, the code None when the state is not known."""
    city, _sep, state = (part.strip() for part in text.partition(','))
    code = state if state in BY_CODE else STATES.get(state) or CITIES.get(city) or STATES.get(city)
    return (f'{city}, {BY_CODE[code]}' if code and city not in STATES else city), code


def sites(answers):
    """The company's sites with their floor area, the largest first."""
    found = {}
    for a in answers:
        for match in AREA.finditer(a['answer']):
            rest = a['answer'][match.end():]
            named = PLACE_BEFORE.match(rest) or PLACE_AFTER.match(rest)
            if named:
                place, code = _place(named.group(1))
                found.setdefault(place, {'place': place, 'area': int(_number(match.group(1))), **({'state': code} if code else {})})
    items = sorted(found.values(), key=lambda s: -s['area'])[:6]
    return block('sites', 'Sites, drawn to scale by floor area', {'items': items}, 'Management or published reporting: floor area.') if items else None


def _share_near(answers, question, words, refuse=None):
    for a in answers:
        if question.search(f"{a['question']} {a['answer']}"):
            for sentence in re.split(r'(?<=[.;])\s', a['answer']):
                if words.search(sentence) and not (refuse and refuse.search(sentence)):
                    match = re.search(rf'({NUMBER})\s?%', sentence)
                    if match:
                        return _neat(_number(match.group(1)))
    return None


PEOPLE_USE = re.compile(r'\b(?:therapist|staff|employee|billable|consultant|technician|driver|crew|team|labou?r)s?\b[^.;]{0,20}utili[sz]ation', re.I)  # how busy people are is no room for more output
OUTPUT = re.compile(r'manufactur|production|\bplants?\b|factory|throughput', re.I)


def capacity(answers):
    """How much of its capacity the company uses, called by what it is: a plant's output, or the rooms and sites of a service."""
    where = re.compile(r'capacity|utili[sz]ation', re.I)
    used = _share_near(answers, where, re.compile(r'utili[sz]ation|of (?:its |their |combined )?capacity|capacity (?:used|in use)', re.I), PEOPLE_USE)
    if used is None or not 0 < used <= 100:
        return None
    makes = any(where.search(f"{a['question']} {a['answer']}") and OUTPUT.search(f"{a['question']} {a['answer']}") for a in answers)
    return block('capacity', 'Production capacity' if makes else 'Capacity in use', {'used': used}, 'Management: capacity in use.')


NONE_ABOVE = re.compile(r'\b(?:no|none|not|never)\b[^.;]{0,60}(?:exceed|over|more than|above|compris|represent)', re.I)


def supplier(answers):
    share = _share_near(answers, re.compile(r'supplier|vendor', re.I), re.compile(r'(?:supplier|vendor)[^.;]*\b(?:purchases|spend|materials|cost)', re.I), NONE_ABOVE)
    return block('supplier', 'Largest supplier', {'share': share}, 'Management: share of purchases.') if share is not None else None


COUNT = rf'(?:{NUMBER}|{"|".join(WORDS)})'
RANGE = re.compile(rf'\b({COUNT})(?:[\s-]*(?:to|–|-)[\s-]*)({COUNT})[\s-]+(day|week|month)s?\b(?=\s*([a-z][a-z -]{{2,44}})?)', re.I)
DAYS = {'day': 1, 'week': 7, 'month': 30}
STAGE = re.compile(r'(?:([a-z][a-z -]*?)\s+)?(lead times?|replenishment(?: cycle)?|payment terms|production (?:time|cycle)|turnaround)', re.I)
TURNS = re.compile(rf'\bturn(?:s|over)?\b[^.\d]{{0,40}}({NUMBER})\s?(?:x|times)|({NUMBER})\s?(?:x|times)[^.]{{0,20}}turn', re.I)


def _count(text):
    return WORDS.get(text.lower()) or _number(text)


def cycle(answers):
    """How long each step of the supply chain takes, and how long stock lasts, in days."""
    items = {}
    for a in answers:
        text = a['answer']
        for match in RANGE.finditer(text):
            low, high, unit = _count(match.group(1)) * DAYS[match.group(3).lower()], _count(match.group(2)) * DAYS[match.group(3).lower()], match.group(4) or ''
            if low >= high or high > 200:
                continue
            stage = STAGE.search(unit)
            if stage:
                what = re.sub(r'\s+cycle$', '', re.sub(r'times$', 'time', stage.group(2).lower()))
                name = 'Supplier payment terms' if what == 'payment terms' else _name(f"{stage.group(1) or ''} {what}")
            elif re.search(r'(?:payment )?terms[^.;]*$', text[:match.start()], re.I):
                name = 'Supplier payment terms'
            else:
                continue
            items.setdefault(name, {'label': name, 'low': int(low), 'high': int(high)})
        turns = TURNS.search(text) if re.search(r'inventor|stock', f"{a['question']} {text}", re.I) else None
        if turns:
            rate = _number(turns.group(1) or turns.group(2))
            if rate > 1:
                items.setdefault('Stock on hand', {'label': 'Stock on hand', 'low': 0, 'high': round(365 / rate)})
    order = sorted(items.values(), key=lambda i: (i['label'] == 'Stock on hand', i['label'] == 'Supplier payment terms', i['high']))
    if len(order) < 2:
        return None
    note = 'Management: times and terms.' + (' Calculated: stock on hand, 365 days divided by inventory turns.' if 'Stock on hand' in items else '')
    return block('cycle', 'Time in the supply chain', {'items': order[-5:], 'unit': 'days'}, note)


SPEND = re.compile(rf'([A-Za-z][A-Za-z /&-]*?)\s+({NUMBER})\s?%[^,;()]*\(\s*({NUMBER})\s?x', re.I)


def media(answers):
    """Where advertising money goes and what each channel returns."""
    for a in answers:
        text = a['answer'].split(':', 1)[-1]
        rows = [{'name': _name(m.group(1)), 'spend': _neat(_number(m.group(2))), 'return': _number(m.group(3))} for m in SPEND.finditer(text)]
        if len(rows) >= 2 and 95 <= sum(r['spend'] for r in rows) <= 105:
            return block('media', 'Where media money goes, and what it returns', {'rows': rows}, 'Management: share of media spend, and sales per dollar of it (ROAS).')
    return None


def recurring(answers):
    share = _share_near(answers, re.compile(r'recurring|subscri', re.I), re.compile(r'subscri\w*[^.;]*share|recurring[^.;]*%|subscriptions? (?:are|is|make|bring|account)', re.I))
    return block('recurring', 'Revenue that recurs', {'share': share}, 'Management: share of revenue from subscriptions.') if share is not None else None


CHURN = re.compile(rf'(?:monthly|a month|per month|each month)[^.;%]{{0,60}}?({NUMBER})\s?%|({NUMBER})\s?%[^.;]{{0,30}}(?:a month|per month|monthly|each month)', re.I)


def retention(answers):
    """The share of subscribers lost each month."""
    for a in answers:
        if re.search(r'churn', f"{a['question']} {a['answer']}", re.I) and not re.search(r'annual', a['answer'], re.I):
            match = CHURN.search(a['answer'])
            if match and 0 < _number(match.group(1) or match.group(2)) <= 40:
                return block('retention', 'Subscribers who stay', {'churn': _neat(_number(match.group(1) or match.group(2)))}, 'Management: monthly churn.')
    return None


ACCOUNT = re.compile(rf'\b(?:the\s+)?((?:largest|biggest|top)\s+(?:\w+\s+)?(?:customers?|clients?|accounts?|ten|five|three|\d+)(?:\s+(?:customers|clients|accounts))?|one\s+[a-z ]{{4,40}}?)\s+'
                     rf'(?:is|are|accounts? for|represents?|makes? up|brings?)\s+(?:about\s+|approximately\s+)?({NUMBER})\s?%', re.I)


def concentration(answers):
    """How much of the sales the largest customers are."""
    for a in answers:
        if re.search(r'customers?\b[^?]*(?:15%|concentrat|comprise)|concentration', a['question'], re.I) and not re.search(r'supplier|vendor|purchases', a['question'], re.I):
            found = [(_name(m.group(1)), _neat(_number(m.group(2)))) for m in ACCOUNT.finditer(a['answer'])]
            found = [(re.sub(r'^One ', 'Largest: one ', n), v) for n, v in found if 0 < v <= 100]
            if found:
                return block('concentration', 'Sales from the largest customers', {'items': [{'label': n, 'value': v} for n, v in found[:4]]}, 'Management: share of sales.')
    return None


HEADCOUNT = re.compile(r'(\d+)\s+(?:full-time |part-time )*(?:staff|employees|people|team members)\s*:\s*([^.;]+)', re.I)


def team(answers):
    """The staff by role, when the roles add up to the total the answer gives."""
    for a in answers:
        match = HEADCOUNT.search(a['answer'])
        if match:
            parts = re.findall(r'(\d+)\s+(?:in\s+)?([a-z][a-z /&-]*?)(?=\s*(?:,|\band\b\s+\d|$))', match.group(2).strip(), re.I)
            items = [{'label': _name(re.sub(r'\s+staff$', '', n)), 'value': int(v)} for v, n in parts]
            if len(items) >= 2 and sum(i['value'] for i in items) == int(match.group(1)):
                return block('team', f'The team of {match.group(1)}, by role', {'items': sorted(items, key=lambda i: -i['value']), 'total': int(match.group(1))}, 'Management: headcount.')
    return None


SPLITS = ((re.compile(r'payer|who pays|insur|medicare|who (?:are|is) your (?:patients|customers)', re.I), 'Who pays'),
          (re.compile(r'referral', re.I), 'Where patients and referrals come from'),
          (re.compile(r'acquire|new customers?|organic|win new', re.I), 'How new customers are won'),
          (re.compile(r'segment|type of customer|industries', re.I), 'Customers by type'))
LEAD_IN = re.compile(r'^(?:new )?(?:customers?|patients?|clients?|orders?)\s+(?:come|are won|arrive)\s+(?:from|through|by)\s+', re.I)
VERB_END = re.compile(r'\s+(?:pays?|brings?|makes? up|accounts? for|gives?|comes? from|come from|provides?)$', re.I)
VALUE_FIRST = re.compile(rf'({NUMBER})\s?%\s+(?:is |are |was |were )?(?:attributed |due )?(?:to|from|by|come from|comes from)\s+([a-z][^%.;]*?)(?=\s+and\s+{NUMBER}\s?%|[.;]|$)', re.I)


def splits(answers):
    """Other wholes the answers divide: payers, referral sources, ways customers are won. [(title, [(name, share)])]."""
    found = []
    for a in answers:
        if PRODUCTS.search(a['question']) or SPEND.search(a['answer']):
            continue
        title = next((t for pattern, t in SPLITS if pattern.search(a['question'])), None)
        if not title or any(t == title for t, _i in found):
            continue
        for sentence in re.split(r'(?<=[.;])\s+', a['answer']):
            items = [(VERB_END.sub('', n), v) for n, v in shares(LEAD_IN.sub('', sentence))]
            if not items:
                pairs = [(_name(n), _number(v)) for v, n in VALUE_FIRST.findall(sentence)]
                items = pairs if len(pairs) >= 2 and 95 <= sum(v for _n, v in pairs) <= 105 else []
            if items and max(v for _n, v in items) <= 95 and not (MIX_QUESTION.search(a['question']) and all(kind_of(n) in ('direct', 'retail', 'marketplace') for n, _v in items)):
                found.append((title, items))
                break
    return found


# ---- the approved accounts -----------------------------------------------------------------------------------------------

def record_of(pages):
    """The approved results in the deck: {'periods', 'revenue', 'grossProfit', 'sde', 'ebitda', 'currency', 'labels'} from the
    financial pages' charts (built from the approved review on every save), or None."""
    found, periods, currency = {}, None, 'USD'
    for page in pages:
        for b in page.get('blocks') or []:
            if b.get('type') != 'chart' or b.get('source') != 'financials' or b.get('format') != 'money' or b.get('chartType') == 'waterfall':
                continue
            if periods is None:
                periods, currency = list(b['categories']), b.get('currency') or 'USD'
            if list(b['categories']) != periods:
                continue
            for s in b['series']:
                name = s['name'].lower()
                key = 'revenue' if name == 'revenue' else 'grossProfit' if name == 'gross profit' else 'sde' if name.endswith('sde') else 'ebitda' if name.endswith('ebitda') else None
                if key:
                    found.setdefault(key, list(s['values']))
                    found.setdefault(f'{key}Label', s['name'])
    if not periods or not found.get('revenue'):
        return None
    empty = [None] * len(periods)
    return {'periods': periods, 'currency': currency, **{k: found.get(k, empty) for k in ('revenue', 'grossProfit', 'sde', 'ebitda')},
            'sdeLabel': found.get('sdeLabel', 'SDE'), 'ebitdaLabel': found.get('ebitdaLabel', 'EBITDA')}


def drivers(record):
    """What moved SDE from the first period to the last: more sales at the first period's margin, a better gross margin, and
    the costs between gross profit and SDE. [{'label', 'value', 'total', 'how'}], or None when a figure is missing or a loss
    makes the split meaningless. The steps add up to the change exactly."""
    if not record or len(record['periods']) < 2:
        return None
    first, last = 0, len(record['periods']) - 1
    try:
        r0, r1 = float(record['revenue'][first]), float(record['revenue'][last])
        g0, g1 = float(record['grossProfit'][first]), float(record['grossProfit'][last])
        s0, s1 = float(record['sde'][first]), float(record['sde'][last])
    except TypeError:
        return None
    if min(r0, r1) <= 0 or s0 <= 0 or s1 <= 0:
        return None
    growth = (r1 - r0) * s0 / r0
    gross = (g1 / r1 - g0 / r0) * r1
    other = s1 - s0 - growth - gross
    name = record.get('sdeLabel') or 'SDE'
    p0, p1 = record['periods'][first], record['periods'][last]
    return [{'label': f'{name} {p0}', 'value': s0, 'total': True, 'how': ''},
            {'label': 'Sales growth', 'value': growth, 'total': False, 'how': f'added sales at the {p0} {name} margin of {s0 / r0 * 100:.1f}%'},
            {'label': 'Gross margin', 'value': gross, 'total': False, 'how': f'gross margin from {g0 / r0 * 100:.1f}% to {g1 / r1 * 100:.1f}%'},
            {'label': 'Other costs, net', 'value': other, 'total': False, 'how': f'costs between gross profit and {name}, from {(g0 - s0) / r0 * 100:.1f}% to {(g1 - s1) / r1 * 100:.1f}% of revenue'},
            {'label': f'{name} {p1}', 'value': s1, 'total': True, 'how': ''}]


# ---- putting them on their pages --------------------------------------------------------------------------------------------

# role: the pages it belongs on, the first one the deck has
HOMES = {'channels': ('business-overview', 'sales-channels-fulfillment', 'customers-market'), 'worth': ('customers-market', 'customers-market-more', 'marketing-traffic', 'business-overview'),
         'recurring': ('customers-market', 'business-overview'), 'mix': ('products-services',), 'sites': ('operations-team', 'suppliers-inventory'),
         'capacity': ('operations-team', 'suppliers-inventory'), 'supplier': ('suppliers-inventory', 'operations-team'), 'cycle': ('suppliers-inventory', 'operations-team'),
         'market': ('industry-market',), 'demand': ('industry-market',), 'awareness': ('industry-market',), 'sizes': ('industry-market',),
         'media': ('marketing-traffic',), 'retention': ('customers-market', 'business-overview'), 'concentration': ('customers-market', 'business-overview'),
         'team': ('operations-team',), 'split': ('customers-market', 'marketing-traffic', 'business-overview'), 'split2': ('customers-market', 'marketing-traffic', 'business-overview')}
WON = 'How new customers are won'  # belongs with the marketing when the deck has such a page


def find(answers, record=None):
    """{role: block} of everything the answers support."""
    answers = facts_of(answers)
    found = {'channels': channels(answers, record), 'worth': worth(answers), 'recurring': recurring(answers), 'mix': mix(answers), 'sites': sites(answers),
             'capacity': capacity(answers), 'supplier': supplier(answers), 'cycle': cycle(answers), 'media': media(answers), 'retention': retention(answers),
             'concentration': concentration(answers), 'team': team(answers)}
    for role, (title, items) in zip(('split', 'split2'), splits(answers)):
        found[role] = block(role, title, {'items': [{'label': n, 'value': _neat(v)} for n, v in items], 'unit': '% of total'})
    return {role: b for role, b in found.items() if b}


def has_exhibits(pages):
    return any(b.get('type') == 'exhibit' for page in pages for b in page.get('blocks') or [])


def attach(pages, answers, record=None, market=None):
    """The pages with each exhibit on its page. A deck that already has exhibits is left alone: they may have been edited."""
    if has_exhibits(pages):
        return pages
    keys, out = {p.get('key'): i for i, p in enumerate(pages) if p.get('key')}, [dict(p) for p in pages]
    for role, found in {**find(answers, record), **(market or {})}.items():
        homes = ('marketing-traffic', *HOMES[role]) if found.get('title') == WON else HOMES[role]
        home = next((k for k in homes if k in keys), None)
        if home is not None:
            page = out[keys[home]]
            page['blocks'] = [*(page.get('blocks') or []), found]
    return out
