"""Typed CIM pages: {key, title, layout, body, blocks}. Pure validation, no database.

A page keeps its plain `body` (what the AI revises and what older versions have) and may carry typed blocks:
text, bullets, KPI tiles, a table, a chart, an image or the seller's questions and answers (the appendix). Blocks
with source 'financials' are rebuilt from the approved financial review and are never edited by the AI. A page may
name its `section` (the CIM puts a divider before each section). Stored pages are canonical: only known keys, empty
values left out, so saving the same content twice gives the same source hash.
"""
import re

from interviews.blocks import CHART_TYPES

LAYOUTS = ('text', 'text-image', 'kpis', 'table', 'chart', 'charts', 'bridge', 'divider', 'notice', 'contents', 'qa')
# The financial pages also draw a waterfall (an earnings bridge); an interview chart has only the interview's types.
PAGE_CHART_TYPES = (*CHART_TYPES, 'waterfall')
BLOCK_TYPES = ('text', 'bullets', 'kpis', 'table', 'chart', 'image', 'qa', 'exhibit')
SOURCES = ('financials', 'interview', 'research', 'broker')
FORMATS = ('money', 'percent', 'number')
KEY_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,59}$')
CURRENCY_RE = re.compile(r'^[A-Z]{3}$')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
MAX_TITLE, MAX_BODY, MAX_SECTION = 200, 20000, 80
MAX_HEADLINE = 160  # the page's takeaway line under its title (the AI writer keeps to about 100 characters)
MAX_CITATIONS = 20
MAX_BLOCKS = 12
MAX_QA = 60  # question/answer pairs in one block
MAX_QUESTION, MAX_ANSWER = 500, 5000


class BlockError(ValueError):
    pass


def _text(value, limit, where, required=False):
    if value is None:
        value = ''
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise BlockError(f'{where} must be text')
    value = str(value).strip()
    if required and not value:
        raise BlockError(f'{where} is empty')
    return value[:limit]


def _list(value, limit, where):
    if not isinstance(value, list):
        raise BlockError(f'{where} must be a list')
    if len(value) > limit:
        raise BlockError(f'{where} has more than {limit} entries')
    return value


def _number(value, where):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BlockError(f'{where} must be a number or empty')
    return value


def _common(block, where):
    out = {'type': block['type']}
    if block.get('source') not in (None, ''):
        if block['source'] not in SOURCES:
            raise BlockError(f'{where}: source must be one of {", ".join(SOURCES)}')
        out['source'] = block['source']
    title = _text(block.get('title'), 200, f'{where} title')
    if title:
        out['title'] = title
    return out


def clean_block(block, where):
    if not isinstance(block, dict) or block.get('type') not in BLOCK_TYPES:
        raise BlockError(f'{where}: type must be one of {", ".join(BLOCK_TYPES)}')
    out = _common(block, where)
    kind = block['type']
    if kind == 'text':
        out['text'] = _text(block.get('text'), 5000, f'{where} text', required=True)
    elif kind == 'bullets':
        items = [_text(i, 600, f'{where} item') for i in _list(block.get('items'), 20, f'{where} items')]
        out['items'] = [i for i in items if i]
        if not out['items']:
            raise BlockError(f'{where}: a bullet list needs at least one item')
    elif kind == 'kpis':
        items = []
        for entry in _list(block.get('items'), 8, f'{where} items'):
            if not isinstance(entry, dict):
                raise BlockError(f'{where}: each KPI is {{"label", "value"}}')
            item = {'label': _text(entry.get('label'), 60, f'{where} label', required=True),
                    'value': _text(entry.get('value'), 40, f'{where} value', required=True)}
            note = _text(entry.get('note'), 120, f'{where} note')
            if note:
                item['note'] = note
            items.append(item)
        if not items:
            raise BlockError(f'{where}: KPI tiles need at least one item')
        out['items'] = items
    elif kind == 'table':
        columns = [_text(c, 80, f'{where} column') for c in _list(block.get('columns'), 10, f'{where} columns')]
        if not columns:
            raise BlockError(f'{where}: a table needs at least one column')
        rows = []
        for row in _list(block.get('rows'), 60, f'{where} rows'):
            cells = [_text(c, 200, f'{where} cell') for c in _list(row, len(columns), f'{where} row')]
            rows.append(cells + [''] * (len(columns) - len(cells)))
        out.update(columns=columns, rows=rows)
    elif kind == 'chart':
        if block.get('chartType') not in PAGE_CHART_TYPES:
            raise BlockError(f'{where}: chartType must be one of {", ".join(PAGE_CHART_TYPES)}')
        categories = [_text(c, 40, f'{where} category', required=True)
                      for c in _list(block.get('categories'), 24, f'{where} categories')]
        series = []
        for entry in _list(block.get('series'), 6, f'{where} series'):
            if not isinstance(entry, dict):
                raise BlockError(f'{where}: each series is {{"name", "values"}}')
            values = [_number(v, f'{where} value') for v in _list(entry.get('values'), 24, f'{where} values')]
            if len(values) != len(categories):
                raise BlockError(f'{where}: each series needs one value per category')
            series.append({'name': _text(entry.get('name'), 60, f'{where} series name', required=True), 'values': values})
        if not categories or not series:
            raise BlockError(f'{where}: a chart needs at least one category and one series')
        out.update(chartType=block['chartType'], categories=categories, series=series)
        if block['chartType'] == 'waterfall':  # which columns are totals (they start at zero), not steps
            totals = _list(block.get('totals') or [], 24, f'{where} totals')
            if any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(categories) for i in totals):
                raise BlockError(f'{where}: totals must be positions of the chart\'s columns')
            out['totals'] = totals
        if block.get('format') not in (None, ''):
            if block['format'] not in FORMATS:
                raise BlockError(f'{where}: format must be one of {", ".join(FORMATS)}')
            out['format'] = block['format']
        if block.get('currency') not in (None, ''):
            if not CURRENCY_RE.match(str(block['currency'])):
                raise BlockError(f'{where}: currency must be a three-letter code such as USD')
            out['currency'] = block['currency']
    elif kind == 'exhibit':  # figures as data (collateral.datasets), drawn by the page's design
        from . import datasets

        problem = datasets.check(block.get('role'), block.get('data'))
        if problem:
            raise BlockError(f'{where}: this exhibit {problem}' if not problem.startswith('role') else f'{where}: {problem}')
        out.update(role=block['role'], data=datasets.canonical(block['data']))
        note = ' '.join(_text(block.get('note'), 400, f'{where} note').split())
        if note:
            out['note'] = note
    elif kind == 'qa':
        items = []
        for entry in _list(block.get('items'), MAX_QA, f'{where} items'):
            if not isinstance(entry, dict):
                raise BlockError(f'{where}: each entry is {{"question", "answer"}}')
            items.append({'question': _text(entry.get('question'), MAX_QUESTION, f'{where} question', required=True),
                          'answer': _text(entry.get('answer'), MAX_ANSWER, f'{where} answer', required=True)})
        if not items:
            raise BlockError(f'{where}: questions and answers need at least one entry')
        out['items'] = items
    else:  # image
        out['fileId'] = _text(block.get('fileId'), 64, f'{where} fileId', required=True)
        caption = _text(block.get('caption'), 300, f'{where} caption')
        if caption:
            out['caption'] = caption
    return out


def _citations(raw, where):
    """The ids of the verified research findings the page relies on (deals.ResearchItem; checked again at approval)."""
    ids = []
    for value in _list(raw, MAX_CITATIONS, f'{where} research'):
        value = str(value or '').strip().lower()
        if not UUID_RE.match(value):
            raise BlockError(f'{where}: research must list research finding ids')
        if value not in ids:
            ids.append(value)
    return ids


# Investment-bank page parts (D79): numbered points, the Executive Summary's snapshot rows, the research sources line.
MAX_POINTS, MAX_POINT_TITLE, MAX_POINT_TEXT = 6, 120, 700
MAX_SNAPSHOT, MAX_SNAPSHOT_CELL = 9, 120
MAX_FACT_LABEL, MAX_FACT_VALUE = 30, 44  # an opening-page fact (deck.facts_for shows values of 44 characters or fewer)
MAX_SOURCES_NOTE = 300
# A composed page (D85): its template, the lede under its title, and whether its cards are numbered.
TEMPLATES = ('feature', 'grid', 'stats-cards', 'flow', 'compare', 'photo-cards', 'highlights', 'timeline', 'chart', 'beside', 'chain')
MAX_LEDE, MAX_FOOTNOTE = 200, 700


def clean_page(page, number):
    """The canonical stored page, or None when the page has no title, text or blocks. `headline` is the page's
    takeaway line; `research_item_ids` (sent by the client as researchItemIds) the research findings it cites."""
    where = f'Page {number}'
    out = {'title': _text(page.get('title'), MAX_TITLE, f'{where} title'),
           'body': _text(page.get('body'), MAX_BODY, f'{where} text')}
    headline = ' '.join(_text(page.get('headline'), MAX_HEADLINE, f'{where} headline').split())
    if headline:
        out['headline'] = headline
    cited = page.get('research_item_ids', page.get('researchItemIds'))
    if cited not in (None, []):
        ids = _citations(cited, where)
        if ids:
            out['research_item_ids'] = ids
    key = str(page.get('key') or '').strip()
    if key:
        if not KEY_RE.match(key):
            raise BlockError(f'{where}: key must be lowercase letters, digits, - or _')
        out['key'] = key
    layout = str(page.get('layout') or '').strip()
    if layout:
        if layout not in LAYOUTS:
            raise BlockError(f'{where}: layout must be one of {", ".join(LAYOUTS)}')
        out['layout'] = layout
    section = ' '.join(_text(page.get('section'), MAX_SECTION, f'{where} section').split())
    if section:
        out['section'] = section
    raw = page.get('blocks')
    if raw not in (None, []):
        blocks = [clean_block(b, f'{where} block {i}') for i, b in enumerate(_list(raw, MAX_BLOCKS, f'{where} blocks'), start=1)]
        out['blocks'] = blocks
    points = []
    for item in _list(page.get('points') or [], MAX_POINTS, f'{where} points'):
        if not isinstance(item, dict):
            raise BlockError(f'{where}: each point needs a title and a text')
        title = ' '.join(_text(item.get('title'), MAX_POINT_TITLE, f'{where} point title').split())
        text = ' '.join(_text(item.get('text'), MAX_POINT_TEXT, f'{where} point text').split())
        if title:
            points.append({'title': title, 'text': text})
    if points:
        out['points'] = points
    rows = []
    for row in _list(page.get('snapshot') or [], MAX_SNAPSHOT, f'{where} snapshot'):
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise BlockError(f'{where}: each snapshot row is a label and a value')
        label = ' '.join(_text(row[0], MAX_SNAPSHOT_CELL, f'{where} snapshot label').split())
        value = ' '.join(_text(row[1], MAX_SNAPSHOT_CELL, f'{where} snapshot value').split())
        if label and value:
            rows.append([label, value])
    if rows:
        out['snapshot'] = rows
    # D107: the broker's changes to the opening page's facts ({label: value}; an empty value hides that fact), made by a
    # revision request. They apply on top of the snapshot rows and the deal's own lines (deck.facts_for).
    edits = page.get('fact_edits', page.get('factEdits'))
    if edits:
        if not isinstance(edits, dict) or len(edits) > MAX_SNAPSHOT:
            raise BlockError(f'{where}: fact edits must be at most {MAX_SNAPSHOT} label: value pairs')
        cleaned = {}
        for label, value in edits.items():
            label, value = ' '.join(str(label).split())[:MAX_FACT_LABEL], ' '.join(str(value or '').split())[:MAX_FACT_VALUE]
            if label:
                cleaned[label] = value
        if cleaned:
            out['fact_edits'] = cleaned
    note = ' '.join(_text(page.get('sources_note', page.get('sourcesNote')), MAX_SOURCES_NOTE, f'{where} sources').split())
    if note:
        out['sources_note'] = note
    template = str(page.get('template') or '').strip()
    if template:
        if template not in TEMPLATES:
            raise BlockError(f'{where}: template must be one of {", ".join(TEMPLATES)}')
        out['template'] = template
        if page.get('numbered') is True:
            out['numbered'] = True
        if page.get('estimates') is True:  # its operating figures are management's own: the slide says so once, at its foot
            out['estimates'] = True
    lede = ' '.join(_text(page.get('lede'), MAX_LEDE, f'{where} lede').split())
    if lede:
        out['lede'] = lede
    footnote = ' '.join(_text(page.get('footnote'), MAX_FOOTNOTE, f'{where} footnote').split())
    if footnote:
        out['footnote'] = footnote
    if not (out['title'] or out['body'] or out.get('blocks') or out.get('points')):
        return None
    return out


def block_lines(block):
    """Plain-text lines for a block, used by the text renderer until each layout draws its blocks natively."""
    kind = block['type']
    if kind == 'exhibit':
        from . import datasets

        return datasets.lines(block)
    lines = [block['title']] if block.get('title') else []
    if kind == 'text':
        lines.append(block['text'])
    elif kind == 'bullets':
        lines += [f'• {i}' for i in block['items']]
    elif kind == 'kpis':
        lines.append('   '.join(f"{i['label']}: {i['value']}" for i in block['items']))
    elif kind == 'table':
        lines.append(' | '.join(block['columns']))
        lines += [' | '.join(row) for row in block['rows']]
    elif kind == 'chart':
        for series in block['series']:
            values = ', '.join(f'{c} {_plain(v, block.get("format"), block.get("currency"))}'
                               for c, v in zip(block['categories'], series['values']))
            lines.append(f"{series['name']}: {values}")
    elif kind == 'qa':
        for item in block['items']:
            lines += [f"Q: {item['question']}", f"A: {item['answer']}"]
    elif block.get('caption'):
        lines.append(block['caption'])
    return lines


CURRENCY_SYMBOLS = {'USD': '$', 'CAD': '$', 'AUD': '$', 'MXN': '$', 'EUR': '€', 'GBP': '£'}


def _plain(value, fmt, currency=None):
    if value is None:
        return 'n/a'
    if fmt == 'money':
        return f'{CURRENCY_SYMBOLS.get(currency or "USD", "")}{value:,.0f}'
    if fmt == 'percent':
        return f'{value:g}%'
    return f'{value:,}' if isinstance(value, int) else f'{value:,.2f}'
