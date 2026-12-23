"""The modules of a composed CIM page (D85) and their text form.

A composed page (page['template'] set) is drawn from modules, the building blocks of an investment bank's slides:

* paragraphs: short prose (the Company Introduction's lead text);
* cards: titled cards, two to eight to a page (highlights, the business model, growth levers);
* stats: figure tiles ("$1.9M / Revenue / 2025"), also the dark "at a glance" sidebar;
* steps: three to five numbered steps of a process (how customers are won, how an order is fulfilled);
* table: a small comparison or milestone table (at most four columns and eight rows);
* takeaway: the bar at the foot of the page ("What a buyer inherits: …");
* timeline: dated milestones, oldest first (renderer i1, D88);
* chart: a small mix or comparison the seller stated ("Own website | 52%"), drawn as a native chart labelled
  seller-stated; approved financial figures never come from here (collateral.financial_pages draws those).

They are kept in the page's body as structured text, so the AI writer, the Principal Editor's checks and corrections, the
broker's text editor and every figure check read and change one text:

    Paragraph text.

    ## Cards
    • Title: text
    ## Figures
    • $1.9M | Revenue | 2025
    ## Steps
    • Title: text
    ## Table
    | Dimension | Company | Typical alternative |
    | Production | In-house | Outsourced |
    ## Takeaway
    Label: text
    ## Timeline
    • 2016: Founded in a home kitchen
    ## Chart
    Title: Revenue by channel (2025)
    • Own website | 52%

from_text() reads it back (tolerant of other bullet marks); the slide builder draws what it returns.
"""
import re

MAX_CARDS, MAX_STATS, MAX_STEPS = 8, 8, 5
MAX_COLUMNS, MAX_ROWS = 6, 8
CARD_TITLE, CARD_TEXT = 60, 420
STAT_VALUE, STAT_LABEL, STAT_NOTE = 18, 40, 80
STEP_TITLE, STEP_TEXT = 40, 260
CELL, TAKEAWAY_LABEL, TAKEAWAY_TEXT = 140, 40, 240
MAX_MILESTONES, MILESTONE_TITLE, MILESTONE_TEXT = 7, 24, 200
MAX_CHART_ITEMS, CHART_LABEL, CHART_TITLE = 8, 40, 80
# The same limits in words, for the AI steps that change a page's text (the writer has its own, tighter ones).
LIMITS_TEXT = (
    f'Length limits, in characters with spaces: a card title {CARD_TITLE}, a card text {CARD_TEXT}; a figure\'s value '
    f'{STAT_VALUE}, a figure\'s label {STAT_LABEL}, a figure\'s note {STAT_NOTE}; a step title {STEP_TITLE}, a step text {STEP_TEXT}; '
    f'a milestone title {MILESTONE_TITLE}, a milestone text {MILESTONE_TEXT}; a table cell {CELL}; a takeaway label {TAKEAWAY_LABEL}, '
    f'a takeaway text {TAKEAWAY_TEXT}. A longer line is refused.')
NAMES = {'cards': 'Cards', 'stats': 'Figures', 'steps': 'Steps', 'table': 'Table', 'takeaway': 'Takeaway',
         'timeline': 'Timeline', 'chart': 'Chart'}
HEADING = re.compile(r'^\s*##\s*(cards|figures|steps|table|takeaway|timeline|chart)\s*$', re.I)
NUMBER = re.compile(r'^\(?([-−]?)\s*([$€£])?\s*(\d[\d,]*(?:\.\d+)?)\s*([kmb%])?\)?$', re.I)
SCALE = {'k': 1e3, 'm': 1e6, 'b': 1e9}
BULLET = re.compile(r'^\s*(?:[-*•▪●–]|\d+[.)])\s+')


def _clean(value, limit):
    """One line of text, cut at a word when it is over the limit (the writer's checks refuse such a reply; this is for a
    broker's own edit)."""
    text = ' '.join(str(value or '').split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut if ' ' not in cut or text[limit] == ' ' else cut.rsplit(' ', 1)[0]


def empty():
    return {'paragraphs': [], 'cards': [], 'stats': [], 'steps': [], 'table': None, 'takeaway': None, 'timeline': [],
            'chart': None}


def chart_value(text):
    """(value, unit) of a chart figure ("52%", "$1.2M", "250"), or None when it is not a single number."""
    match = NUMBER.match(str(text or '').strip())
    if not match:
        return None
    sign, currency, digits, suffix = match.groups()
    value = float(digits.replace(',', '')) * SCALE.get((suffix or '').lower(), 1)
    value = -value if sign else value
    return value, '%' if suffix == '%' else (currency or '')


def _chart_display(value, unit):
    if unit == '%':
        return f'{value:g}%'
    return f'{unit}{value:,.0f}' if unit else f'{value:,g}'


def _titled(items, title_limit, text_limit, most):
    found = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get('title'), title_limit).rstrip('.:')
        if title:
            found.append({'title': title, 'text': _clean(item.get('text'), text_limit)})
    return found[:most]


def clean(modules):
    """The modules with their limits applied (anything missing or malformed left out)."""
    modules = modules or {}
    out = empty()
    out['paragraphs'] = [p for p in (_clean(p, 20000) for p in modules.get('paragraphs') or [] if isinstance(p, str)) if p]
    out['cards'] = _titled(modules.get('cards'), CARD_TITLE, CARD_TEXT, MAX_CARDS)
    out['steps'] = _titled(modules.get('steps'), STEP_TITLE, STEP_TEXT, MAX_STEPS)
    for item in modules.get('stats') or []:
        if isinstance(item, dict) and _clean(item.get('value'), STAT_VALUE) and _clean(item.get('label'), STAT_LABEL):
            out['stats'].append({'value': _clean(item['value'], STAT_VALUE), 'label': _clean(item['label'], STAT_LABEL),
                                 'note': _clean(item.get('note'), STAT_NOTE)})
    out['stats'] = out['stats'][:MAX_STATS]
    table = modules.get('table')
    if isinstance(table, dict):
        columns = [_clean(c, CELL) for c in (table.get('columns') or [])][:MAX_COLUMNS]
        rows = []
        for row in table.get('rows') or []:
            if isinstance(row, (list, tuple)):
                cells = [_clean(c, CELL) for c in row][:len(columns)]
                cells = [c[:-1] if c.endswith('.') and c.count('.') == 1 else c for c in cells]  # a cell is a phrase
                cells += [''] * (len(columns) - len(cells))
                if any(cells):
                    rows.append(cells)
        if len(columns) >= 2 and rows:
            out['table'] = {'columns': columns, 'rows': rows[:MAX_ROWS]}
    out['timeline'] = _titled(modules.get('timeline'), MILESTONE_TITLE, MILESTONE_TEXT, MAX_MILESTONES)
    chart = modules.get('chart')
    if isinstance(chart, dict):
        items = []
        for item in chart.get('items') or []:
            if isinstance(item, dict) and _clean(item.get('label'), CHART_LABEL) and isinstance(item.get('value'), (int, float)):
                items.append({'label': _clean(item['label'], CHART_LABEL), 'value': float(item['value'])})
        if items:
            out['chart'] = {'title': _clean(chart.get('title'), CHART_TITLE), 'items': items[:MAX_CHART_ITEMS],
                            'unit': chart.get('unit') if chart.get('unit') in ('%', '$', '€', '£') else ''}
    takeaway = modules.get('takeaway')
    if isinstance(takeaway, dict) and _clean(takeaway.get('text'), TAKEAWAY_TEXT):
        out['takeaway'] = {'label': _clean(takeaway.get('label'), TAKEAWAY_LABEL).rstrip(':'),
                           'text': _clean(takeaway['text'], TAKEAWAY_TEXT)}
    return out


def has_modules(modules):
    return any(modules.get(k) for k in ('cards', 'stats', 'steps', 'table', 'takeaway', 'timeline', 'chart'))


def to_text(modules):
    """The page's body text from its modules."""
    modules = clean(modules)
    parts = ['\n\n'.join(modules['paragraphs'])] if modules['paragraphs'] else []
    if modules['cards']:
        parts.append('## Cards\n' + '\n'.join(f"• {c['title']}: {c['text']}".rstrip(': ') for c in modules['cards']))
    if modules['stats']:
        parts.append('## Figures\n' + '\n'.join(
            '• ' + ' | '.join(p for p in (s['value'], s['label'], s['note']) if p) for s in modules['stats']))
    if modules['steps']:
        parts.append('## Steps\n' + '\n'.join(f"• {s['title']}: {s['text']}".rstrip(': ') for s in modules['steps']))
    if modules['table']:
        lines = [modules['table']['columns']] + modules['table']['rows']
        parts.append('## Table\n' + '\n'.join('| ' + ' | '.join(cells) + ' |' for cells in lines))
    if modules['timeline']:
        parts.append('## Timeline\n' + '\n'.join(f"• {m['title']}: {m['text']}".rstrip(': ') for m in modules['timeline']))
    if modules['chart']:
        c = modules['chart']
        lines = ([f"Title: {c['title']}"] if c['title'] else []) + [
            f"• {i['label']} | {_chart_display(i['value'], c['unit'])}" for i in c['items']]
        parts.append('## Chart\n' + '\n'.join(lines))
    if modules['takeaway']:
        t = modules['takeaway']
        parts.append('## Takeaway\n' + (f"{t['label']}: {t['text']}" if t['label'] else t['text']))
    return '\n\n'.join(parts)


def _pair(line):
    title, sep, text = line.partition(': ')
    return {'title': title.strip(), 'text': text.strip()} if sep else {'title': line.strip(), 'text': ''}


def from_text(body):
    """The modules of a page from its body text (to_text's form; other bullet marks are accepted)."""
    found = empty()
    section, prose, table_lines, takeaway = None, [], [], []
    chart = {'title': '', 'items': [], 'unit': ''}
    for raw in str(body or '').replace('\r\n', '\n').split('\n'):
        match = HEADING.match(raw)
        if match:
            section = match.group(1).lower()
            continue
        line = raw.strip()
        if section is None:
            prose.append(raw)
            continue
        if not line:
            continue
        if section in ('cards', 'steps', 'timeline'):
            found[section].append(_pair(BULLET.sub('', line)))
        elif section == 'chart':
            if not BULLET.match(line) and line.lower().startswith('title:'):
                chart['title'] = line.split(':', 1)[1].strip()
                continue
            label, _sep, figure = BULLET.sub('', line).rpartition('|')
            parsed = chart_value(figure) if label.strip() else None
            if parsed:
                chart['items'].append({'label': label.strip(), 'value': parsed[0]})
                chart['unit'] = chart['unit'] or parsed[1]
        elif section == 'figures':
            cells = [c.strip() for c in BULLET.sub('', line).split('|')]
            found['stats'].append({'value': cells[0], 'label': cells[1] if len(cells) > 1 else '',
                                   'note': ' | '.join(cells[2:]) if len(cells) > 2 else ''})
        elif section == 'table':
            table_lines.append([c.strip() for c in line.strip('|').split('|')])
        else:
            takeaway.append(line)
    found['paragraphs'] = [' '.join(p.split()) for p in re.split(r'\n\s*\n', '\n'.join(prose)) if p.strip()]
    if table_lines:
        found['table'] = {'columns': table_lines[0], 'rows': table_lines[1:]}
    if chart['items']:
        found['chart'] = chart
    if takeaway:
        found['takeaway'] = _pair(' '.join(takeaway))
        found['takeaway'] = {'label': found['takeaway']['title'] if found['takeaway']['text'] else '',
                             'text': found['takeaway']['text'] or found['takeaway']['title']}
    return clean(found)


def readable(body):
    """The page text without its markup, for other writers (the listing writer, research) and the reviewers."""
    modules = from_text(body)
    if not has_modules(modules):
        return str(body or '').strip()
    lines = list(modules['paragraphs'])
    lines += [f"{c['title']}: {c['text']}".rstrip(': ') for c in modules['cards'] + modules['steps']]
    lines += [f"{s['value']} {s['label']}" + (f" ({s['note']})" if s['note'] else '') for s in modules['stats']]
    if modules['table']:
        lines += [f"{row[0]}: {'; '.join(c for c in row[1:] if c)}" for row in modules['table']['rows']]
    lines += [f"{m['title']}: {m['text']}".rstrip(': ') for m in modules['timeline']]
    if modules['chart']:
        c = modules['chart']
        lines += ([c['title']] if c['title'] else []) + [f"{i['label']}: {_chart_display(i['value'], c['unit'])}"
                                                         for i in c['items']]
    if modules['takeaway']:
        t = modules['takeaway']
        lines.append(f"{t['label']}: {t['text']}" if t['label'] else t['text'])
    return '\n'.join(lines)


def shortened(body):
    """What reading this page text back would cut short (a label, note, title or card over its limit), or None: a correction
    or a revision must not lose words that way."""
    section = None
    limits = {'cards': (CARD_TITLE, CARD_TEXT), 'steps': (STEP_TITLE, STEP_TEXT), 'timeline': (MILESTONE_TITLE, MILESTONE_TEXT),
              'takeaway': (TAKEAWAY_LABEL, TAKEAWAY_TEXT)}
    for raw in str(body or '').split('\n'):
        match = HEADING.match(raw)
        if match:
            section = match.group(1).lower()
            continue
        line = BULLET.sub('', raw.strip())
        if not line or section is None:
            continue
        if section in limits:
            pair = _pair(line)
            parts = zip((pair['title'], pair['text']), limits[section]) if pair['text'] else [(pair['title'], limits[section][1])]
        elif section == 'figures':
            parts = zip([c.strip() for c in line.split('|')], (STAT_VALUE, STAT_LABEL, STAT_NOTE))
        elif section == 'table':
            parts = [(c.strip(), CELL) for c in line.strip('|').split('|')]
        else:
            continue
        for text, limit in parts:
            if len(text) > limit:
                return f'"{text[:60]}" is longer than {limit} characters'
    return None
