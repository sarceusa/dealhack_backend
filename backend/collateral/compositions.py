"""Page compositions of renderer j1 (D90): one function a page design. Each takes the page's content (a plain dict: words and
figures only, no sizes, positions or colours) and returns its elements. The planner chooses a design from what a page has; the
writer never sees a coordinate; nothing here writes a sentence.

Four kinds, so that a deck does not read as one page repeated: editorial (a dark column that carries the argument), image-led
(the company's own picture runs to the page's edge), diagram-led (a process, a flow, a roadmap) and table-led. Every page has
a small topic label, a title that states the conclusion, and at the foot of each exhibit where its figures come from. Text
follows the scale in collateral.drawing; a page that is too full loses content, never type size.

`side` ('left' or 'right') says where the leading part of a page stands; the planner alternates it."""
import re

from . import exhibits as ex
from . import measure
from .drawing import BODY, FOOTER, LABEL, NOTE, box, height_of, para, run, words

WIDTH, HEIGHT = 13.333, 7.5
LEFT, WIDE = 0.55, 12.233
RIGHT = LEFT + WIDE
TOP, BOTTOM = 1.62, 6.88
TITLE_SIZE = 24
SPARE = 0.96  # a balanced title still fits its two lines in this share of its width: renderers break a little wider (D103)
ONE_LINE = 0.36  # what a page with a one-line title gains
SHADES = ('p1', 'p2', 'p3', 'p4')
KINDS = {'panels': 'diagram', 'cover': 'image', 'executive': 'editorial', 'statement': 'editorial', 'highlights': 'exhibit', 'numbered': 'table', 'model': 'diagram', 'chain': 'diagram',
         'timeline': 'diagram', 'operations': 'diagram', 'roadmap': 'diagram', 'portfolio': 'image', 'photo': 'image', 'market': 'table', 'ledger': 'table', 'schedule': 'table',
         'metrics': 'table', 'media': 'table', 'performance': 'exhibit', 'drivers': 'exhibit', 'bridge': 'exhibit', 'pair': 'exhibit', 'exhibit': 'exhibit', 'rail': 'editorial',
         'rows': 'table', 'columns': 'table'}


# ---- what pages share ------------------------------------------------------------------------------------------------------

def title_box(text, logo=False, width=None):
    """(width, lines) of an action title: two lines are balanced, so no word is left alone on the second."""
    width = width or WIDE - (1.5 if logo else 0.4)
    lines = measure.line_count(text, width, TITLE_SIZE, True)
    least = width * 0.55
    while lines == 2 and width > least and measure.line_count(text, (width - 0.1) * SPARE, TITLE_SIZE, True) == 2:
        width -= 0.1
    if measure.line_count(text, width * SPARE, TITLE_SIZE, True) > lines:
        lines += 1  # it fits only with nothing to spare: laid out as one line longer, so it never runs into the page
    return width + 0.12, lines


def top_of(page, width=None):
    """Where the exhibits start: a page with a one-line title gives them the second line's room."""
    return TOP if title_box(page['title'], page.get('logo'), width)[1] > 1 else TOP - ONE_LINE


def footer(number, company, brokerage, notice='', mark=None, dark=0.0, dark_from=None):
    """The foot of a content page: the company and what the document is, the brokerage's mark and the page number. `dark`: how
    much of the page's left side is a dark column the footer's first part stands on; `dark_from`: where a dark area on the right
    begins, which then carries the brokerage and the page number."""
    ink, soft = ('white', 'fieldSoft') if dark else ('p1', 'grey')
    label = notice or 'Confidential'
    start, end = dark + 0.42 if dark else LEFT, dark_from - 0.4 if dark_from else RIGHT
    elements = [box('footer rule', 'line', start, 7.03, end - start, 0, colour='hair')]
    if dark:
        room = dark - LEFT - 0.2
        while measure.text_width(company, FOOTER, True) > room * 1.9 and ' ' in company:  # a very long name takes two lines at most
            company = company.rstrip('…').rsplit(' ', 1)[0] + '…'
        elements += [words('footer', LEFT, 6.86, room, 0.52, para(run(company, FOOTER, ink, True)), para(run(label, FOOTER, soft)), anchor='middle')]
    else:
        while measure.text_width(f'{company}   {label}', FOOTER, False) > 8.3 and ' ' in company:  # one line, whatever the name
            company = company.rstrip('…').rsplit(' ', 1)[0] + '…'
        elements.append(words('footer', LEFT, 7.1, 8.6, 0.2, para(run(company, FOOTER, ink, True), run(f'   {label}', FOOTER, soft))))
    if mark and not dark_from:
        elements.append(box('brokerage mark', 'photo', RIGHT - 1.95, 7.07, 1.4, 0.27, picture=mark, whole=True, align='right'))
    else:
        elements.append(words('footer brokerage', RIGHT - 3.0, 7.1, 2.45, 0.2, para(run(brokerage, FOOTER, 'fieldSoft' if dark_from else 'grey'), align='right')))
    elements.append(words('page number', RIGHT - 0.5, 7.1, 0.5, 0.2, para(run(str(number), FOOTER, 'white' if dark_from else 'p1', True), align='right')))
    return elements


def _short(text, most):
    return text if len(text) <= most else text[:most - 1].rsplit(' ', 1)[0] + '…'


def head(page, x=LEFT, width=None):
    """Topic, action title, and the company's logo when there is one."""
    title_w, lines = title_box(page['title'], page.get('logo'), width)
    size = TITLE_SIZE if lines <= 2 else 20 if measure.line_count(page['title'], (title_w - 0.12) * SPARE, 20, True) <= 2 else 18
    elements = [words('topic', x, 0.36, min(9, width or 9), 0.2, para(run(page['topic'].upper(), NOTE, 'accentText', True, spacing=80))),
                words('title', x, 0.59, title_w, 0.88, para(run(page['title'], size, 'p1', True), leading=0.95))]
    if page.get('logo') and not width:
        elements.append(box('company logo', 'photo', RIGHT - 1.15, 0.3, 1.15, 0.95, picture=page['logo'], whole=True, align='right'))
    return elements


def _fit(paras_of, width, room, sizes):
    """(paragraphs, size) at the largest of `sizes` that fits the room; the smallest when none does."""
    for size in sizes:
        found = paras_of(size)
        if height_of(found, width) <= room:
            return found, size
    return paras_of(sizes[-1]), sizes[-1]


def _flow_rows(name, items, x, y, w, h, title_w=0.0, sizes=(14, 13, BODY, 12, 11.5, 11), most=0.62):
    """Titled points as rows under hairlines: the title beside its text (title_w) or above it. The rows share the height by
    what each needs, so the space between them is even."""
    text_w = w - title_w - (0.25 if title_w else 0)

    def needs(size):
        found = []
        for item in items:
            title = height_of([para(run(item['title'], size + (1 if title_w else 1.5), bold=True))], (title_w or w) - 0.05) if item.get('title') else 0
            text = height_of([para(run(item['text'], size), leading=1.02)], text_w) if item.get('text') else 0
            found.append(max(title, text) if title_w else title + text + 0.03)
        return found
    pad = 0.2
    size = next((s for s in sizes if sum(needs(s)) + pad * len(items) <= h), sizes[-1])
    tall = needs(size)
    spare = max(0.0, (h - sum(tall)) / max(1, len(items)))
    spare = min(spare, most if len(items) > 3 else max(most, 1.2))  # a few short rows spread over the page (D103)
    elements = []
    for index, (item, need) in enumerate(zip(items, tall), start=1):
        row_h = need + spare
        if index > 1:
            elements.append(box(f'{name} rule {index}', 'line', x, y, w, 0, colour='hair'))
        if title_w:
            elements += [words(f'{name} {index} title', x, y, title_w, row_h, para(run(item['title'], size + 1, 'p1', True)), anchor='middle'),
                         words(f'{name} {index}', x + title_w + 0.25, y, text_w, row_h, para(run(item['text'], size), leading=1.02), anchor='middle')]
        else:
            paras = ([para(run(item['title'], size + 1.5, 'p1', True), after=2)] if item.get('title') else []) + ([para(run(item['text'], size), leading=1.02)] if item.get('text') else [])
            elements.append(words(f'{name} {index}', x, y, w, row_h, *paras, anchor='middle'))
        y += row_h
    if elements and sum(tall) > h + 0.03:  # even the smallest type does not fit: say so, so the page is written shorter or goes on over two slides
        elements[-1]['over'] = 1
    return elements


def _takeaway(page, x=LEFT, w=WIDE, y=None):
    """What the page means for a buyer, as one line at its foot."""
    item = page.get('takeaway')
    if not item:
        return [], BOTTOM
    paras = [para(run(f"{item['label']}   ", 13, 'accentText', True) if item.get('label') else run(''), run(item['text'], 13))]
    height = height_of(paras, w) + 0.24
    top = BOTTOM - height
    return [box('takeaway rule', 'line', x, top, w, 0, colour='accent', weight=1.5), words('takeaway', x, top, w, height, *paras, anchor='middle')], top - 0.18


# ---- the opening -------------------------------------------------------------------------------------------------------------

PANEL = 5.35  # the cover's panel for the company


def cover(page):
    """The company on paper, its product on the brokerage's colour. The panel carries the company's logo in its own colours, the name and
    what it is; the field beside it a cut-out product, a photo that fills it, or the revenue record; the figures stand under that."""
    picture, shape = page.get('picture'), page.get('pictureShape')  # 'cut', 'wide' or 'tall'
    left, text_w, figures = 0.75, PANEL - 1.3, page.get('figures') or []
    x, foot = PANEL + 0.55, 5.35
    elements = [box('field', 'shape', PANEL, 0, WIDTH - PANEL + 0.02, HEIGHT, fill='field')]
    if picture and shape == 'cut':
        elements.append(box('photo', 'photo', PANEL + 0.3, 0.5, WIDTH - PANEL - 0.6, foot - 0.75, picture=picture, whole=True))
    elif picture:
        elements.append(box('photo', 'photo', PANEL, 0, WIDTH - PANEL, foot, picture=picture))
    y = 1.15
    if page.get('logo'):
        elements.append(box('company logo', 'photo', left - 0.02, 0.6, 2.3, 1.3, picture=page['logo'], whole=True, align='left'))
        y = 2.2
    elements.append(words('document', left, y, text_w, 0.25, para(run('CONFIDENTIAL INFORMATION MEMORANDUM', NOTE, 'accentText', True, spacing=100))))
    title = lambda n: [para(run(page['company'], n, 'p1', True), leading=0.9)]  # noqa: E731
    size = next((n for n in (46, 42, 38, 34, 30, 27) if height_of(title(n), text_w) <= 1.5 and all(measure.text_width(word, n, True) <= text_w for word in page['company'].split())), 24)
    used = height_of(title(size), text_w)
    elements.append(words('company', left, y + 0.34, text_w, max(0.6, used), *title(size)))
    y += 0.34 + used + 0.16
    low = 5.72 if page.get('mark') else 6.1
    if page.get('proposition'):
        paras, _size = _fit(lambda n: [para(run(page['proposition'], n, 'ink'), leading=1.05)], text_w, low - 0.25 - y, (17, 16, 15, 14, 13, 12))
        elements.append(words('proposition', left, y, text_w, low - 0.25 - y, *paras))
    elements.append(box('prepared rule', 'line', left, low, 0.9, 0, colour='accent', weight=2))
    if page.get('mark'):
        elements.append(box('brokerage mark', 'photo', left - 0.02, low + 0.14, 1.9, 0.52, picture=page['mark'], whole=True, align='left'))
    elements.append(words('prepared by', left, 6.5 if page.get('mark') else 6.24, text_w, 0.24, para(run(f"Prepared by {page['brokerage']}", LABEL, 'p1', True), run(f"     {page['date']}", LABEL, 'grey'))))
    if page.get('notice'):
        elements.append(words('notice', left, 6.8 if page.get('mark') else 6.54, text_w, 0.4, para(run(page['notice'], NOTE, 'grey'))))
    record = page.get('record') if not picture else None
    if record:
        w, base, high = WIDTH - x - 0.75, 4.65, 3.35
        step = w / len(record['periods'])
        elements += [words('record heading', x, 0.62, w, 0.25, para(run(record['heading'], 12, 'fieldSoft', True))),
                     box('record chart', 'graph', x, base - high, w, high, kind='column', bare=True, categories=record['periods'], gap=34, top=max(record['values']) * 1.16,
                         format=record['format'], plot=(0, 0, 1, 1), labelSize=18 if len(record['periods']) < 5 else 12, ink='white',
                         series=[{'name': 'Revenue', 'values': record['values'], 'fill': ['p2'] * (len(record['values']) - 1) + ['accent']}])]
        elements += [words(f'record period {i + 1}', x + i * step, base + 0.08, step, 0.25, para(run(p, BODY if len(record['periods']) < 5 else NOTE, 'white', True), align='center')) for i, p in enumerate(record['periods'])]
    if figures:
        wide = WIDTH - x - 0.55
        step = wide / max(3, len(figures))
        elements.append(box('figures rule', 'line', x, foot + 0.28, wide, 0, colour='accent', weight=1.5))
        for index, (value, label, note) in enumerate(figures):
            elements.append(words(f'figure {index + 1}', x + index * step, foot + 0.45, step - 0.1, 1.15, para(run(value, 30, 'white', True), leading=0.95), para(run(label, BODY, 'white', True)), para(run(note, NOTE, 'fieldSoft'))))
    return elements


COLUMN = 4.75  # the dark column of an editorial page


def _dark_column(page, texts, sizes=(15, 14, 13, 12), foot=6.75):
    """An editorial page's dark column: topic, title and the argument in the reversed colours."""
    w, title = COLUMN - LEFT - 0.42, page['title']
    size = next((s for s in (26, 24, 22, 20) if measure.line_count(title, w, s, True) <= 5), 18)
    title_h = height_of([para(run(title, size, bold=True), leading=0.97)], w)
    top = 0.72 + title_h + 0.3
    paras, _size = _fit(lambda s: [p for t in texts for p in ([para(run(t['title'], s + 1, 'white', True), after=2)] if t.get('title') else []) + [
        para(run(t['text'], s, 'fieldSoft'), after=9, leading=1.04)]], w, foot - top, sizes)
    return [box('column', 'shape', 0, 0, COLUMN, HEIGHT, fill='field'), words('topic', LEFT, 0.42, w, 0.2, para(run(page['topic'].upper(), NOTE, 'accentOnField', True, spacing=80))),
            words('title', LEFT, 0.72, w, title_h + 0.05, para(run(title, size, 'white', True), leading=0.97)),
            box('column rule', 'line', LEFT, top - 0.12, 0.9, 0, colour='accent', weight=2),
            words('argument', LEFT, top, w, foot - top, *paras)]


def _column_holds(page, texts):
    """Whether the dark column holds these texts at a comfortable size."""
    w = COLUMN - LEFT - 0.42
    size = next((s for s in (26, 24, 22, 20) if measure.line_count(page['title'], w, s, True) <= 5), 18)
    room = 6.75 - (0.72 + height_of([para(run(page['title'], size, bold=True), leading=0.97)], w) + 0.3)
    return height_of([p for t in texts for p in ([para(run(t['title'], 14, bold=True), after=2)] if t.get('title') else []) + [para(run(t['text'], 13), after=9, leading=1.04)]], w) <= room


def executive(page):
    """Editorial. The dark column says what the company is, with its facts at the foot; beside it stand four figures, the record, and
    the three points of the case. A page without separate points argues in the column instead."""
    x, thesis = COLUMN + 0.45, page['thesis']
    w = RIGHT - x
    if page.get('intro'):
        held, elements = 0, _dark_column(page, [{'title': '', 'text': page['intro']}], sizes=(16, 15, 14, 13, 12), foot=5.1 if page.get('facts') else 6.75)
        facts = page.get('facts') or []
        for index, (label, value) in enumerate(facts):  # two columns of facts under the argument
            fx, fy = LEFT + (index % 2) * 1.95, 5.42 + (index // 2) * 0.66
            elements.append(words(f'fact {index + 1}', fx, fy, 1.85, 0.62, para(run(label, NOTE, 'accentOnField', True)), para(run(value, 11.5, 'white'), leading=0.98)))
        if facts:
            elements.append(box('facts rule', 'line', LEFT, 5.3, COLUMN - LEFT - 0.42, 0, colour='fieldSoft', weight=0.5))
        facts = []
    else:
        held = next((n for n in range(min(4, len(thesis)), 1, -1) if _column_holds(page, thesis[:n]) and len(thesis) - n != 1 or n == len(thesis) and _column_holds(page, thesis)), 1)
        elements, facts = _dark_column(page, thesis[:held]), page.get('facts') or []
    figures, y = page['figures'][:4], 0.42
    if figures:
        step = w / len(figures)
        for index, (value, label, note) in enumerate(figures):
            if index:
                elements.append(box(f'headline divider {index}', 'line', x + index * step - 0.14, y + 0.06, 0, 0.84, colour='p3'))
            elements.append(words(f'headline {index + 1}', x + index * step, y, step - 0.22, 1.0, para(run(value, 28, 'p1', True), leading=0.92), para(run(label, 12, 'ink', True)),
                                  para(run(note, NOTE, 'grey'))))
        y += 1.22
    facts_h = 0.62 if facts else 0
    more = thesis[held:held + 3]
    more_w = (w - 0.35 * (len(more) - 1)) / len(more) if more else w
    size = next((n for n in (13, BODY, 12, 11.5) if max((height_of([para(run(t['text'], n), leading=1.02)], more_w) for t in more), default=0) <= 1.25), 11)
    paras = [[para(run(t['title'], size + 1.5, 'p1', True), after=2)] * bool(t.get('title')) + [para(run(t['text'], size), leading=1.02)] for t in more]
    more_h = max((height_of(p, more_w) for p in paras), default=0) + (0.16 if more else 0)
    foot = BOTTOM - facts_h - (0.2 if facts else 0) - more_h - (0.2 if more else 0)
    record = page.get('record')
    if record:
        found, (cx, cy, cw, ch) = ex.framed('record', x, y, w, foot - y, record['heading'], record['unit'], record['source'])
        elements += found + ex.columns_with_strip('record', cx, cy, cw, ch, record['periods'], record['values'], record['format'], record['strip'][:3], label_w=1.3, row_h=0.27)
        y = foot + 0.2
    for index, part in enumerate(paras):
        px = x + index * (more_w + 0.35)
        elements += [box(f'thesis {held + index + 1} rule', 'line', px, y, more_w, 0, colour='accent' if not index else 'p1', weight=1.25),
                     words(f'thesis {held + index + 1}', px, y + 0.08, more_w, more_h - 0.08 if record else BOTTOM - facts_h - 0.4 - y, *part)]
    if facts:
        step, fy = w / len(facts), BOTTOM - facts_h
        elements.append(box('facts rule', 'line', x, fy, w, 0, colour='p1', weight=1.0))
        for index, (label, value) in enumerate(facts):
            elements.append(words(f'fact {index + 1}', x + index * step, fy + 0.08, step - 0.15, facts_h - 0.08, para(run(label, NOTE, 'grey')), para(run(value, 11.5, 'ink', True))))
    return elements


def statement(page):
    """Editorial. One idea carries the page: the dark column argues it, and up to four points beside it bear it out."""
    x = COLUMN + 0.5
    lead, rest = page['points'][0], page['points'][1:]
    elements = _dark_column(page, [lead])
    foot = BOTTOM
    if page.get('takeaway'):
        found, foot = _takeaway(page, x, RIGHT - x)
        elements += found
    return elements + _flow_rows('point', rest, x, 0.42, RIGHT - x, foot - 0.42, sizes=(16, 15, 14, 13, BODY, 12, 11.5, 11), most=1.15)


# ---- reasons -------------------------------------------------------------------------------------------------------------------

def _reason_chart(name, chart, x, y, w, h):
    """The native chart beside a reason, with its names and its legend in the page's own type."""
    if chart['kind'] == 'column':  # the periods under the columns are ours, so the columns get the room
        step = w / len(chart['categories'])
        return [box(f'{name} chart', 'graph', x, y, w, h, bare=True, plot=(0, 0, 1, (h - 0.24) / h), labelSize=13, **chart),
                box(f'{name} base', 'line', x, y + h - 0.24, w, 0, colour='p1', weight=1.0)] + [
                    words(f'{name} period {n + 1}', x + n * step, y + h - 0.2, step, 0.2, para(run(c, LABEL, 'grey'), align='center')) for n, c in enumerate(chart['categories'])]
    names = chart.get('names', 0.27)
    rest = {k: v for k, v in chart.items() if k not in ('names', 'kind')}
    if chart['kind'] == 'bar':
        return [box(f'{name} chart', 'graph', x, y, w, h, kind='bar', plot=(names, 0, 1 - names, 1), size=LABEL, labelSize=13, gap=45, **rest)]

    keys, legend = ex.legend(name, 0, 0, w * (1 - names), [(s['name'], s['fill'] if isinstance(s['fill'], str) else s['fill'][0]) for s in chart['series']])
    legend += 0.06
    return [box(f'{name} chart', 'graph', x, y, w, h - legend, kind='stackbar', format='0"%"', top=100, gap=26, plot=(names, 0, 1 - names, 1), size=LABEL, labelSize=12,
                bare=len(chart['categories']) == 1, **rest),
            *({**e, 'x': round(e['x'] + x + w * names, 3), 'y': round(e['y'] + y + h - legend + 0.05, 3)} for e in keys)]


def highlights(page):
    """The strongest reasons with their proof, their figure and its chart; up to three more in short below them."""
    top = top_of(page)
    note = para(run(page['source'], NOTE, 'grey'))
    note_h = height_of([note], WIDE) + 0.04
    further = page.get('further') or []
    band_h = 1.12 if further else 0
    lower = BOTTOM - note_h - 0.1 - band_h
    row_h = (lower - (0.12 if further else 0) - top) / len(page['rows'])
    claim_w, figure_x, chart_x = 5.0, LEFT + 5.45, LEFT + 7.7
    elements = head(page) + [words('page source', LEFT, BOTTOM - note_h, WIDE, note_h, note, anchor='bottom')]
    for index, row in enumerate(page['rows'], start=1):
        y = top + (index - 1) * row_h
        text, _size = _fit(lambda s: [para(run(row['title'], 16 if s >= 12 else 14, 'p1', True), after=3), para(run(row['text'], s), leading=1.02)], claim_w, row_h - 0.08, (BODY, 12, 11.5, 11))
        elements += [box(f'reason {index} rule', 'line', LEFT, y, WIDE, 0, colour='p1' if index == 1 else 'hair', weight=1.0 if index == 1 else 0.75),
                     words(f'reason {index}', LEFT, y, claim_w, row_h, *text, anchor='middle'),
                     words(f'reason {index} figure', figure_x, y, 2.05, row_h, para(run(row['value'], 34 if len(row['value']) < 7 else 28, 'accentText' if row.get('lead') else 'p1', True), leading=0.9),
                           para(run(row['label'], LABEL, 'grey')), anchor='middle')]
        elements += _reason_chart(f'reason {index}', row['chart'], chart_x, y + 0.13, RIGHT - chart_x, row_h - 0.26)
    if further:
        gap = 0.3
        each = (WIDE - 0.4 - gap * (len(further) - 1)) / len(further)
        elements.append(box('further band', 'shape', LEFT, lower, WIDE, band_h, fill='p5'))
        for index, row in enumerate(further, start=1):
            x = LEFT + 0.2 + (index - 1) * (each + gap)
            value_w = measure.text_width(row['value'], 24, True) + 0.25 if row.get('value') else 0
            if value_w:
                elements.append(words(f'further {index} figure', x, lower, value_w, band_h, para(run(row['value'], 24, 'p1', True)), anchor='middle'))
            text, _size = _fit(lambda s: [para(run(row['title'], 13, 'p1', True), after=1), para(run(row['text'], s))], each - value_w, band_h - 0.06, (12, 11.5, 11))
            elements.append(words(f'further {index}', x + value_w, lower + 0.08, each - value_w, band_h - 0.08, *text))
    return elements


def numbered(page):
    """Table-led. Reasons or points in order of weight, each a numeral, a claim and its proof across the page."""
    top = top_of(page)
    elements, foot = _takeaway(page)
    items = page['points']
    figures = page.get('figures') or []
    if figures:
        foot -= 1.0
        elements += ex.ribbon('figures', LEFT, foot + 0.06, WIDE, 0.94, figures[:4])
        foot -= 0.12
    title_w, text_w = 4.3, WIDE - 0.75 - 4.3 - 0.3

    def needs(size):
        return [max(height_of([para(run(i['title'], size + 2, bold=True))], title_w), height_of([para(run(i['text'], size), leading=1.02)], text_w)) + 0.2 for i in items]
    size = next((s for s in (14, 13, BODY, 12, 11.5, 11) if sum(needs(s)) <= foot - top), 11)
    tall = needs(size)
    spare = min(0.5, max(0.0, (foot - top - sum(tall)) / len(items)))
    y = top
    for index, (item, need) in enumerate(zip(items, tall), start=1):
        row_h = need + spare
        elements += [box(f'point {index} rule', 'line', LEFT, y, WIDE, 0, colour='p1' if index == 1 else 'hair', weight=1.0 if index == 1 else 0.75),
                     words(f'point {index} number', LEFT, y, 0.7, row_h, para(run(str(index), 26, 'accentText' if index == 1 else 'p2', True)), anchor='middle'),
                     words(f'point {index} title', LEFT + 0.75, y, title_w, row_h, para(run(item['title'], size + 2, 'p1', True)), anchor='middle'),
                     words(f'point {index}', LEFT + 0.75 + title_w + 0.3, y, text_w, row_h, para(run(item['text'], size), leading=1.02), anchor='middle')]
        y += row_h
    return head(page) + elements


# ---- how the business works ---------------------------------------------------------------------------------------------------

def _channel_table(name, channels, x, y, w, h, most=0.6):
    """The channels with their shares as bars; with dollars and gross profit when the margins agree with the accounts."""
    rows, full = channels['rows'], 'profit' in channels['rows'][0]
    if full:
        columns = [{'label': 'Channel', 'w': 1.85}, {'label': 'Revenue', 'w': 0.85, 'align': 'right'}, {'label': '% of revenue', 'w': 1.45},
                   {'label': 'Gross margin', 'w': 1.0, 'align': 'right'}, {'label': 'Gross profit', 'w': 0.95, 'align': 'right'}, {'label': '% of gross profit', 'w': 1.6}]
        cells = [[run(c['name'], 12, 'p1', True), c['revenue'], '', c['margin'], c['profit'], ''] for c in rows]
        total = channels['total']
        cells.append([run('Total', 12, 'p1', True), total['revenue'], '', total['margin'], total['profit'], ''])
        grid = ex.table(name, x, y, w, h, columns, cells, strong=[len(cells) - 1], most=most)
        lead = max(range(len(rows)), key=lambda i: rows[i]['profitShare'])
        shades = [SHADES[min(i, 3)] for i in range(len(rows))]
        most = max(max(r['share'], r['profitShare']) for r in rows)
        found = ex.table_bars(f'{name} revenue', grid, 2, [r['share'] for r in rows], most, shades)
        return [grid] + found + ex.table_bars(f'{name} profit', grid, 5, [r['profitShare'] for r in rows], most, ['accent' if i == lead else s for i, s in enumerate(shades)])
    grid = ex.table(name, x, y, w, h, [{'label': 'Channel', 'w': 1}, {'label': '% of revenue', 'w': 2}], [[run(c['name'], 13, 'p1', True), ''] for c in rows], most=0.7)
    return [grid] + ex.table_bars(name, grid, 1, [r['share'] for r in rows], max(r['share'] for r in rows), ['accent'] + ['p2'] * (len(rows) - 1), bar_h=0.26)


def business_model(page):
    """Diagram-led. How the company makes money: the chain with its figures, then where the money comes from."""
    top = top_of(page)
    elements, start = head(page), top
    if page.get('stages'):
        elements += ex.value_chain('chain', LEFT, top, WIDE, page['stages'])
        start = top + 1.62
        if page.get('loop'):
            loop_y, label_w = top + 1.62, measure.text_width(page['loop'], 12, True) + 0.4
            first, last = LEFT + 1.15, RIGHT - 1.2
            elements += [box('loop down', 'line', last, loop_y - 0.13, 0, 0.13, colour='accent', weight=1.25),
                         box('loop back', 'line', last, loop_y, first - last, 0, colour='accent', weight=1.25),
                         box('loop up', 'line', first, loop_y, 0, -0.16, colour='accent', weight=1.25, arrow=True),
                         box('loop label', 'shape', LEFT + (WIDE - label_w) / 2, loop_y - 0.14, label_w, 0.28, fill='paper', inset=0,
                             paras=[para(run(page['loop'], 12, 'accentText', True), align='center')], text=page['loop'])]
            start = top + 2.06
    points = page.get('points') or []
    channels, worth = page['channels'], page.get('worth')
    foot = BOTTOM
    if points and not page.get('stages'):  # no chain: what the company does stands under the table
        foot = top + 2.95
        cell = (WIDE - 0.4 * (len(points[:3]) - 1)) / len(points[:3])
        for index, point in enumerate(points[:3]):
            px = LEFT + index * (cell + 0.4)
            text, _s = _fit(lambda s: [para(run(point['title'], 14, 'p1', True), after=3), para(run(point['text'], s), leading=1.03)], cell, BOTTOM - foot - 0.42, (13, BODY, 12, 11.5, 11))
            elements += [box(f'point {index + 1} rule', 'line', px, foot + 0.28, cell, 0, colour='p1', weight=1.0), words(f'point {index + 1}', px, foot + 0.38, cell, BOTTOM - foot - 0.38, *text)]
    left_w = 7.55 if worth else WIDE
    found, inner = ex.framed('channels', LEFT, start, left_w, foot - start, channels['heading'], channels['unit'], channels['source'])
    x, y, w, h = inner
    if channels.get('finding'):
        text = [para(run(channels['finding'], 12, 'p1', True), leading=1.0)]
        need = height_of(text, w) + 0.06
        elements.append(words('channels finding', x, y + h - need, w, need, *text, anchor='bottom'))
        h -= need + 0.06
    elements += found + _channel_table('channels', channels, x, y, w, h, most=0.6 if page.get('stages') or points else 0.92)
    if worth:
        wx = LEFT + left_w + 0.45
        found, (cx, cy, cw, ch) = ex.framed('worth', wx, start, RIGHT - wx, foot - start, worth['heading'], worth['unit'], worth['source'])
        elements += found + ex.ranked_bars('worth', cx, cy + 0.02, cw, ch * 0.66, worth['items'], fmt=worth['format'], label_share=0.42, gap=38)
        elements.append(words('worth finding', cx, cy + ch * 0.68, cw, ch * 0.32, para(run(worth['figure'], 24, 'accentText', True), run(f"  {worth['finding']}", BODY)), anchor='middle'))
    return elements


def chain(page):
    """Diagram-led. A process across the page, each step with its text, and what bears on it below."""
    top = top_of(page)
    steps, points = page['steps'], page.get('points') or []
    elements, foot = _takeaway(page)
    count = len(steps)
    step = (WIDE - 0.06 * (count - 1)) / count
    text_w = step - 0.26
    room = (foot - top) * 0.86 - 0.6
    if points:  # the steps may take what the points under them leave
        under = max(height_of([para(run(p['title'], 13.5, bold=True), after=3), para(run(p['text'], 12), leading=1.03)], (WIDE - 0.4 * (len(points) - 1)) / len(points)) for p in points)
        room = max((foot - top) * 0.5 - 0.6, foot - top - under - 1.35)
    _paras, size = _fit(lambda s: [para(run(max((i['text'] for i in steps), key=len), s), leading=1.03)], text_w, room, (14, 13, BODY, 12, 11.5, 11))
    title_size = 13 if all(measure.text_width(i['title'], 13, True) < step - 0.62 for i in steps) else LABEL
    band = 0.5 if all(measure.text_width(i['title'], title_size, True) < step - 0.62 for i in steps) else 0.66
    tall = max(height_of([para(run(i['text'], size), leading=1.03)], text_w) for i in steps)
    for index, item in enumerate(steps):
        x = LEFT + index * (step + 0.06)
        elements += [box(f'step {index + 1}', 'shape', x, top, step, band, form='step' if index == 0 else 'chevron', point=0.3, fill='p1' if index % 2 == 0 else 'p2', inset=0.16 if index == 0 else 0.3,
                         paras=[para(run(item['title'], title_size, 'white', True))], text=item['title']),
                     words(f'step {index + 1} text', x + 0.06, top + band + 0.16, text_w, tall + 0.05, para(run(item['text'], size), leading=1.03))]
        if index:
            elements.append(box(f'step {index} rule', 'line', x - 0.06, top + band + 0.18, 0, max(0.4, tall - 0.05), colour='hair'))
    if points:
        y = top + band + 0.16 + tall + 0.3
        gap = 0.4
        cell = (WIDE - gap * (len(points) - 1)) / len(points)
        for index, point in enumerate(points):
            x = LEFT + index * (cell + gap)
            text, _s = _fit(lambda s: [para(run(point['title'], s + 1.5, 'p1', True), after=3), para(run(point['text'], s), leading=1.03)], cell, foot - y - 0.1, (14, 13, BODY, 12, 11.5, 11))
            elements += [box(f'point {index + 1} rule', 'line', x, y, cell, 0, colour='p1', weight=1.0), words(f'point {index + 1}', x, y + 0.1, cell, foot - y - 0.1, *text)]
    return head(page) + elements


def timeline(page):
    """Diagram-led. Dated milestones on one line, above and below it in turn, with where the business stands today."""
    top = top_of(page)
    items, points = page['milestones'], page.get('points') or []
    elements, foot = _takeaway(page)
    zone = (foot - top) * (0.62 if points else 0.95)
    axis = top + zone / 2
    step = WIDE / len(items)
    elements.append(box('axis', 'line', LEFT, axis, WIDE, 0, colour='p1', weight=2))
    room = zone / 2 - 0.2
    text_w = min(step * 1.7, 3.6) if len(items) > 2 else step - 0.3
    for index, item in enumerate(items):
        x = LEFT + index * step
        w = min(text_w, RIGHT - x)
        text, _s = _fit(lambda s: [para(run(item['title'], 18, 'p1', True), leading=0.95), para(run(item['text'], s), leading=1.02)], w - 0.2, room, (13, BODY, 12, 11.5, 11))
        above = index % 2 == 0
        elements += [box(f'mark {index + 1}', 'shape', x, axis - 0.08, 0.16, 0.16, form='oval', fill='accent' if index == len(items) - 1 else 'p1'),
                     words(f'milestone {index + 1}', x, axis - 0.18 - room if above else axis + 0.18, w - 0.2, room, *text, anchor='bottom' if above else 'top')]
    if points:
        y = top + zone + 0.16
        cell = (WIDE - 0.4 * (len(points) - 1)) / len(points)
        for index, point in enumerate(points):
            x = LEFT + index * (cell + 0.4)
            text, _s = _fit(lambda s: [para(run(point['title'], s + 1.5, 'p1', True), after=2), para(run(point['text'], s), leading=1.02)], cell, foot - y - 0.1, (13, BODY, 12, 11.5, 11))
            elements += [box(f'point {index + 1} rule', 'line', x, y, cell, 0, colour='hair'), words(f'point {index + 1}', x, y + 0.1, cell, foot - y - 0.1, *text)]
    return head(page) + elements


# ---- products, market, operations ---------------------------------------------------------------------------------------------

REST = re.compile(r'^(?:all |the )?(?:other|rest|remaining|\d+\+)', re.I)  # the part of a mix that is no one product


def portfolio(page):
    """Image-led. The company's product runs to the page's corner; what sets the range apart stands beside it, and how sales
    spread over the range runs along the foot as one bar. Without a picture the spread leads, each product's area drawn to its
    share."""
    mix, points = page['mix'], page['points']
    bar_h = 0.62
    if page.get('picture'):
        closing, foot = _takeaway(page)
        photo_x, photo_h = 6.35, 4.45 - (BOTTOM - foot) * 0.45  # a takeaway takes its room from the photo
        title_w = photo_x - LEFT - 0.35
        elements = closing + [box('photo', 'photo', photo_x, 0, WIDTH - photo_x, photo_h, picture=page['picture'])] + head({**page, 'logo': None}, width=title_w)
        lines = title_box(page['title'], None, title_w)[1]
        top = 1.62 if lines > 1 else 1.26
        elements += _flow_rows('point', points, LEFT, top, title_w, photo_h + 0.05 - top, title_w=1.35, sizes=(13, BODY, 12, 11.5, 11))
        y = photo_h + 0.22  # (no logo here: the product in the photo carries it)
        found, (x, y, w, h) = ex.framed('mix', LEFT, y, WIDE, foot - y, mix['heading'], mix['unit'], mix['source'])
        total = sum(i[1] for i in mix['items'])
        lead = max((v for n, v in mix['items'] if not REST.match(n)), default=0)
        shades, plain = [], 0
        for n, v in mix['items']:  # the best seller in the accent, the rest of the range as a pale remainder
            shades.append('p4' if REST.match(n) else 'accent' if v == lead and 'accent' not in shades else ('p1', 'p2')[plain % 2])
            plain += shades[-1] in ('p1', 'p2')
        elements += found + [box('mix chart', 'graph', x, y + bar_h / 2 - 0.5 + 0.06, w, 1.0, kind='stackbar', categories=['Share'], bare=True, format='0"%"', gap=0, top=total,
                                 plot=(0, 0.5 - bar_h / 2, 1, bar_h), labelSize=16, series=[{'name': n, 'values': [v], 'fill': c} for (n, v), c in zip(mix['items'], shades)])]
        left = x
        for index, (name, value) in enumerate(mix['items'], start=1):
            part = w * value / total
            elements.append(words(f'mix name {index}', left + 0.02, y + bar_h + 0.1, max(part - 0.08, 0.7), 0.42, para(run(name, 12 if part > 1.15 else LABEL, 'ink', True))))
            left += part
        return elements
    top = top_of(page)
    left_w = 7.3
    x0, x1 = (LEFT, LEFT + left_w + 0.5) if page.get('side') != 'right' else (RIGHT - left_w, LEFT)
    closing, foot = _takeaway(page)
    elements, (x, y, w, h) = ex.framed('mix', x0, top, left_w, foot - top, mix['heading'], mix['unit'], mix['source'])
    elements += closing
    items = [(n, v) for n, v in mix['items']]
    order = sorted(items, key=lambda i: -i[1])
    shade = {n: ('p4' if REST.match(n) else SHADES[min(i, 2)]) for i, (n, _v) in enumerate(o for o in order if not REST.match(o[0]))}
    elements += ex.mosaic('mix', x, y + 0.04, w, h - 0.04, [(n, v, shade.get(n, 'p4')) for n, v in items])
    return head(page) + elements + _flow_rows('point', points, x1, top, WIDE - left_w - 0.5, foot - top, sizes=(14, 13, BODY, 12, 11.5, 11))


def _per_row(elements, values):
    """[(element, its row's value)] of table_bars' elements, which come two a row."""
    return [(e, values[int(e['name'].rsplit(' ', 1)[1]) - 1]) for e in elements]


def market(page):
    """Table-led. One table compares the market on one source, one period and one definition. The company's own growth stands
    apart from it with its own basis, and what buyers want is a third, separate block."""
    top = top_of(page)
    peers, own = page['peers'], page.get('own')
    lower = [b for b in (page.get('demand'), page.get('awareness')) if b]
    points = page.get('points') or []
    closing, foot = _takeaway(page)
    mid = top + (3.0 if lower or points else foot - top)
    left_w = 8.35 if own else WIDE
    elements = head(page) + closing
    found, (x, y, w, h) = ex.framed('peers', LEFT, top, left_w, mid - top - 0.22, peers['heading'], peers['unit'], peers['source'])
    # a column the source does not give is not drawn; a single gap in one is a dash
    shares, changes = [r.get('share') for r in peers['rows']], [r.get('change') for r in peers['rows']]
    with_share, with_change = sum(v is not None for v in shares) >= 2, sum(v is not None for v in changes) >= 2
    columns = [{'label': '', 'w': 1.9}, {'label': 'Sales', 'w': 0.8, 'align': 'right'}] + ([{'label': 'Share of category', 'w': 2.0}] if with_share else []) + ([{'label': 'Change in the year', 'w': 2.5}] if with_change else [])
    rows = [[run(r['name'], 12.5, 'p1', True), r['sales'], *(['' if r.get('share') is not None else '\u2014'] if with_share else []), *(['' if r.get('change') is not None else '\u2014'] if with_change else [])] for r in peers['rows']]
    grid = ex.table('peers', x, y, w, h, columns, rows, most=0.6)
    elements += found + [grid]
    if with_share:
        elements += [e for e, v in _per_row(ex.table_bars('peers share', grid, 2, [v or 0 for v in shares], 100, ['p1' if r.get('whole') else 'p2' for r in peers['rows']]), shares) if v is not None]
    if with_change:
        plain = [v or 0 for v in changes]
        elements += [e for e, v in _per_row(ex.table_bars('peers change', grid, 2 + with_share, plain, max(max(plain), 0.01), ['p2' if c >= 0 else 'p3' for c in plain], texts=[f'{c:+.1f}%' for c in plain]), changes) if v is not None]
    if own:
        ox = LEFT + left_w + 0.4
        ow = RIGHT - ox
        elements += [box('own panel', 'shape', ox, top, ow, mid - top - 0.22, fill='field'),
                     words('own', ox + 0.22, top + 0.16, ow - 0.44, mid - top - 0.54, para(run(own['heading'], 12, 'accentOnField', True), after=5), para(run(own['value'], 34, 'white', True), leading=0.92),
                           para(run(own['label'], BODY, 'white', True), after=7), para(run(own['basis'], NOTE, 'fieldSoft'), leading=1.03))]
    x, room = LEFT, foot - mid
    parts = lower + ([{'points': points}] if points else [])
    gap = 0.45
    each = (WIDE - gap * (len(parts) - 1)) / max(1, len(parts))
    for index, part in enumerate(parts):
        if 'points' in part:
            elements += _flow_rows('point', part['points'], x, mid, each, room, sizes=(13, BODY, 12, 11.5, 11))
        else:
            name = 'demand' if part is page.get('demand') else 'awareness'
            found, (cx, cy, cw, ch) = ex.framed(name, x, mid, each, room, part['heading'], part['unit'], part['source'])
            elements += found
            values = [i[1] for i in part['items']]
            if name == 'demand':
                elements.append(box('demand chart', 'graph', cx, cy, cw, ch, kind='column', categories=[i[0] for i in part['items']], gap=60, top=max(values) * 1.28, format='0"%"', size=LABEL, labelSize=13,
                                    series=[{'name': part['heading'], 'values': values, 'fill': ['p3'] * (len(values) - 1) + ['p1']}]))
            else:
                elements += ex.ranked_bars('awareness', cx, cy + 0.04, cw, ch - 0.08, part['items'], label_share=0.27, gap=45, size=12, top=max(values) * 1.3)
        x += each + gap
    return elements


def _sites(page, x, y, w, room):
    """Where the sites are and, under the map, how full they are."""
    sites, use = page['sites'], page.get('use')
    use_h = 1.32 if use else 0
    elements, (cx, cy, cw, ch) = ex.framed('sites', x, y, w, room - use_h, sites['heading'], '', sites['source'])
    elements += ex.us_map('sites', cx, cy, cw, ch, sites['items'])
    if use:
        found, (cx, cy, cw, ch) = ex.framed('capacity', x, y + room - use_h + 0.2, w, use_h - 0.2, use['heading'])
        elements += found + ex.split_bar('capacity', cx, cy + 0.03, cw, use['parts'], h=0.34, size=LABEL)
    return elements


SHARP = 115  # dots an inch a picture on a page is given at least


def _sites_with_pictures(page, y, foot):
    """The map on the left; beside it the company's own pictures side by side, in their usual wide shape so a small photo is not
    blown up, with what they show under them."""
    map_w, names = 5.2, page['pictures'][:4]
    x, w, room = LEFT + map_w + 0.5, WIDE - map_w - 0.5, foot - y
    across = 1 if len(names) == 1 else 2
    each = (w - 0.14 * (across - 1)) / across
    each = min([each, *(page['pixels'][n] / SHARP for n in names if n in (page.get('pixels') or {}))])
    high = min(each * 0.62, room * 0.55)
    elements = _sites(page, LEFT, y, map_w, room)
    for i, name in enumerate(names):
        elements.append(box(f'operations photo {i + 1}', 'photo', x + (i % across) * (each + 0.14), y + (i // across) * (high + 0.14), each, high, picture=name))
    top = y + ((len(names) + across - 1) // across) * (high + 0.14) + 0.16
    return elements + (_flow_rows('point', page['points'], x, top, w, foot - top, sizes=(14, 13, BODY, 12, 11.5, 11)) if page.get('points') else [])


def operations(page):
    """Diagram-led. What comes in, what the sites do with it and where it goes, every band drawn to its share; then where the
    sites are, how long the money is tied up, and the company's own pictures of the work."""
    top = top_of(page)
    flow = page.get('flow')
    closing, foot = _takeaway(page)
    elements, y = head(page) + closing, top
    if flow:
        found, (x, fy, w, h) = ex.framed('flow', LEFT, top, WIDE, 2.55, flow['heading'], flow['unit'], flow['source'])
        elements += found + ex.flow('flow', x, fy + 0.06, w, h - 0.08, flow['sources'], flow['middle'], flow['targets'])
        y = top + 2.55 + 0.24
    if page.get('pictures') and page.get('sites') and not flow and not page.get('cycle') and not page.get('team'):
        return elements + _sites_with_pictures(page, y, foot)
    parts = [k for k in ('sites', 'cycle', 'team', 'pictures', 'points') if page.get(k)]
    weight = {'sites': 1.05, 'cycle': 1.3, 'team': 1.0, 'pictures': 0.95, 'points': 1.0}
    gap = 0.42
    unit = (WIDE - gap * (len(parts) - 1)) / sum(weight[p] for p in parts)
    x, room = LEFT, foot - y
    for part in parts:
        w = unit * weight[part]
        if part == 'sites':
            elements += _sites(page, x, y, w, room)
        elif part == 'cycle':
            cycle = page['cycle']
            found, (cx, cy, cw, ch) = ex.framed('cycle', x, y, w, room, cycle['heading'], cycle['unit'], cycle['source'])
            text = [para(run(cycle['finding'], 12), leading=1.02)] if cycle.get('finding') else []
            text_h = height_of(text, cw) + 0.1 if text else 0
            elements += found + ex.range_bars('cycle', cx, cy + 0.02, cw, ch - text_h - 0.06, cycle['items'], 'days', cycle['top'], label_share=0.36)
            if text:
                elements.append(words('cycle finding', cx, cy + ch - text_h, cw, text_h, *text, anchor='bottom'))
        elif part == 'team':
            elements += _panel('team', page['team'], x, y, w, room)
        elif part == 'pictures':
            names = page['pictures'][:2]
            each = (room - 0.12 * (len(names) - 1)) / len(names)
            elements += [box(f'operations photo {i + 1}', 'photo', x, y + i * (each + 0.12), w, each, picture=n) for i, n in enumerate(names)]
        else:
            elements += _flow_rows('point', page['points'], x, y, w, room - 0.2, sizes=(13, BODY, 12, 11.5, 11))  # LibreOffice sets small type a little looser than measured
        x += w + gap
    return elements


def media(page):
    """Table-led. Where the advertising money goes and what each channel returns, with what the page says about it."""
    top = top_of(page)
    rows, points = page['media']['rows'], page.get('points') or []
    elements, foot = _takeaway(page)
    left_w = 7.6 if points else WIDE
    x0, x1 = (LEFT, LEFT + left_w + 0.5) if page.get('side') != 'right' else (RIGHT - left_w, LEFT)
    found, (x, y, w, h) = ex.framed('media', x0, top, left_w, foot - top, page['media']['heading'], '', page['media']['source'])
    grid = ex.table('media', x, y, w, h, [{'label': 'Channel', 'w': 1.5}, {'label': 'Share of spend', 'w': 1.7}, {'label': 'Sales per dollar spent', 'w': 1.7}], [[run(r['name'], 13, 'p1', True), '', ''] for r in rows], most=0.85)
    best = max(range(len(rows)), key=lambda i: rows[i]['return'])
    elements += found + [grid] + ex.table_bars('media spend', grid, 1, [r['spend'] for r in rows], max(r['spend'] for r in rows), 'p2', bar_h=0.26)
    elements += ex.table_bars('media return', grid, 2, [r['return'] for r in rows], max(r['return'] for r in rows), ['accent' if i == best else 'p1' for i in range(len(rows))],
                              texts=[f"{r['return']:.1f}x" if any(r['return'] % 1 for r in rows) else f"{r['return']:g}x" for r in rows], bar_h=0.26)
    return head(page) + elements + (_flow_rows('point', points, x1, top, WIDE - left_w - 0.5, foot - top) if points else [])


# ---- the accounts ---------------------------------------------------------------------------------------------------------------

def performance(page):
    """The record: growth, and what it earned, read down each period; then how each dollar of revenue was used."""
    top = top_of(page)
    record, cost, notes = page['record'], page.get('cost'), page.get('notes')
    left_w = 7.2 if cost or notes else WIDE
    elements, (x, y, w, h) = ex.framed('record', LEFT, top, left_w, BOTTOM - top, record['heading'], record['unit'], record['source'])
    elements += ex.columns_with_strip('record', x, y, w, h, record['periods'], record['values'], record['format'], record['strip'], marker=record.get('marker'),
                                      label_w=1.45, row_h=0.33 if len(record['strip']) < 6 else 0.29, size=12.5 if len(record['periods']) < 5 else LABEL)
    rx = LEFT + left_w + 0.55
    rw = RIGHT - rx
    mid = top + 3.05 if cost and notes else top if notes else BOTTOM + 0.22
    if cost:
        found, (x, y, w, h) = ex.framed('cost', rx, top, rw, mid - top - 0.22, cost['heading'], cost['unit'], cost['source'])
        elements += found + ex.shares_by_period('cost', x, y + 0.02, w, h - 0.02, cost['periods'], cost['parts'])
    if notes:
        found, (x, y, w, h) = ex.framed('notes', rx, mid, rw, BOTTOM - mid, notes['heading'])
        elements += found
        step = min(1.1, h / len(notes['items']))
        for index, (value, text) in enumerate(notes['items']):
            ny = y + index * step
            if index:
                elements.append(box(f'notes rule {index}', 'line', x, ny, w, 0, colour='hair'))
            elements += [words(f'notes figure {index + 1}', x, ny, 1.25, step, para(run(value, 22, 'accentText' if index == 0 else 'p1', True)), anchor='middle'),
                         words(f'notes text {index + 1}', x + 1.35, ny, w - 1.35, step, para(run(text, BODY), leading=1.0), anchor='middle')]
    return head(page) + elements


def drivers(page):
    """What moved earnings from the first period to the last: a native waterfall across the page, each step explained under it."""
    top = top_of(page)
    data = page['drivers']
    steps = data['steps']
    how_h = 1.32
    elements, (x, y, w, h) = ex.framed('drivers', LEFT, top, WIDE, BOTTOM - top, data['heading'], data['unit'], data['source'])
    elements += ex.waterfall('drivers', x, y, w, h - how_h, steps, data['format'], data['labels'], size=13)
    column = w / len(steps)
    base = y + h - how_h
    for index, step in enumerate(steps):
        if step.get('how'):
            elements += [box(f'drivers how rule {index + 1}', 'line', x + index * column + 0.1, base + 0.12, column - 0.2, 0, colour='accent', weight=1.25),
                         words(f'drivers how {index + 1}', x + index * column + 0.1, base + 0.2, column - 0.2, how_h - 0.24, para(run(step['how'][:1].upper() + step['how'][1:], 12), leading=1.02))]
    return head(page) + elements


def bridge(page):
    """How the period's result becomes adjusted earnings: a native waterfall beside its table."""
    top = top_of(page)
    data = page['bridge']
    periods = data.get('periods') or []
    table_w = 3.95 if not periods else 4.7 + 0.6 * (len(periods) - 2)
    elements, (x, y, w, h) = ex.framed('bridge', LEFT, top, WIDE - table_w - 0.45, BOTTOM - top, data['heading'], data['unit'], data['source'])
    elements += ex.waterfall('bridge', x, y, w, h, data['steps'], data['format'], data['labels'], size=LABEL)
    found, (x, y, w, h) = ex.framed('bridge table', RIGHT - table_w, top, table_w, BOTTOM - top, data['tableHeading'], data.get('tableUnit', ''))
    columns = [{'label': '', 'w': 1.72}] + [{'label': p, 'w': 1.12, 'align': 'right'} for p in periods] if periods else [{'label': '', 'w': 0.62}, {'label': '', 'w': 0.38, 'align': 'right'}]
    return head(page) + elements + found + [ex.table('bridge', x, y, w, h, columns, data['rows'], head=bool(periods), most=0.46, strong=data['strong'])]


def pair(page):
    """Two native charts side by side with their key figures under them (accounts without everything the drivers need)."""
    top = top_of(page)
    charts = page['charts'][:2]
    note = para(run(page['source'], NOTE, 'grey'))
    note_h = height_of([note], WIDE) + 0.05
    figures = page.get('figures') or []
    foot = BOTTOM - note_h - (1.12 if figures else 0)
    gap = 0.5
    each = (WIDE - gap * (len(charts) - 1)) / len(charts)
    elements = head(page) + [words('page source', LEFT, BOTTOM - note_h, WIDE, note_h, note, anchor='bottom')]
    if figures:
        elements += ex.ribbon('figures', LEFT, foot + 0.06, WIDE, 0.96, figures[:5])
    for index, chart in enumerate(charts):
        found, (x, y, w, h) = ex.framed(f'chart {index + 1}', LEFT + index * (each + gap), top, each, foot - top - 0.1, chart['heading'], chart['unit'])
        many = len(chart['series']) > 1
        fills = ['p1', 'accent', 'p2', 'p3']
        if many:
            elements += ex.legend(f'chart {index + 1}', x, y + h - 0.24, w, [(s['name'], c) for s, c in zip(chart['series'], fills)])[0]
            h -= 0.3
        values = [v for s in chart['series'] for v in s['values'] if v is not None]
        elements += found + [box(f'chart {index + 1} graph', 'graph', x, y, w, h, kind='column', categories=chart['categories'], gap=55, top=max(values + [0]) * 1.18 or 1, low=min(0, *values) * 1.25,
                                 format=chart['format'], size=LABEL, labelSize=LABEL, series=[{'name': s['name'], 'values': s['values'], 'fill': c} for s, c in zip(chart['series'], fills)])]
    return elements


def schedule(page):
    """Table-led. The accounts as a bank prints them: every period, totals in bold, the latest period tinted."""
    top = top_of(page)
    columns, rows = page['columns'], page['rows']
    note = para(run(page['source'], NOTE, 'grey'))
    note_h = height_of([note], WIDE) + 0.06
    label = 3.4 if len(columns) < 7 else 2.5
    spec = [{'label': c, 'w': label if i == 0 else 1.6, 'align': 'left' if i == 0 else 'right'} for i, c in enumerate(columns)]
    strong = [i for i, r in enumerate(rows) if i in (page.get('strong') or ())]
    width = WIDE if len(columns) > 2 else 8.0
    grid = ex.table('schedule', LEFT, top, width, BOTTOM - top - note_h - 0.12, spec, rows, sizes=(13, BODY, 12, 11.5, 11, NOTE), most=0.6, strong=strong, tint=len(columns) - (2 if str(columns[-1]).startswith('%') else 1) if len(columns) > 2 else None, inset=True)
    return head(page) + [grid, words('page source', LEFT, BOTTOM - note_h, WIDE, note_h, note, anchor='bottom')]


# ---- what comes next ----------------------------------------------------------------------------------------------------------------

PHASES = ('Now', 'Next', 'Later')


def roadmap(page):
    """Diagram-led. The initiatives in order of priority: why each pays, when and with what effect on the operation, what it waits for,
    and an illustration of what it is worth. Each question has its own column, so the initiatives compare line by line."""
    top, lanes = top_of(page), page['lanes']
    closing, foot = _takeaway(page)
    note = para(run(page['source'], NOTE, 'grey'))
    note_h = height_of([note], WIDE) + 0.05
    worth, needs = any(lane.get('worth') for lane in lanes), any(lane.get('needs') for lane in lanes)
    rank_w, gap = 0.42, 0.28
    needs_w, worth_w = 2.2 if needs else 0, 2.15 if worth else 0
    name_w = 3.55 if needs and worth else 4.1
    name_x = LEFT + rank_w
    track_x = name_x + name_w + gap
    track_w = RIGHT - track_x - sum(v + gap for v in (needs_w, worth_w) if v)
    needs_x, worth_x = track_x + track_w + gap, RIGHT - worth_w
    head_h, foot, phase = 0.34, foot - note_h - 0.08, track_w / 3
    elements = head(page) + closing + [words('page source', LEFT, foot + 0.08, WIDE, note_h, note, anchor='bottom'), box('lanes rule', 'line', LEFT, top + head_h - 0.04, WIDE, 0, colour='p1', weight=1.0),
                                       words('initiative heading', name_x, top, name_w, 0.26, para(run('Initiative and rationale', LABEL, 'grey', True)))]
    for index, name in enumerate(PHASES):
        elements.append(words(f'phase {name}', track_x + index * phase + 0.04, top, phase, 0.26, para(run(name, 13, 'p1', True))))
        elements.append(box(f'phase {name} edge', 'line', track_x + index * phase, top + head_h, 0, foot - top - head_h, colour='hair', dash=True))
    if needs:
        elements.append(words('needs heading', needs_x, top, needs_w, 0.26, para(run('Depends on', LABEL, 'grey', True))))
    if worth:
        elements.append(words('worth heading', worth_x, top, worth_w, 0.26, para(run('Illustrative impact', LABEL, 'grey', True))))
    lane_h = (foot - top - head_h) / len(lanes)
    for index, lane in enumerate(lanes, start=1):
        y = top + head_h + (index - 1) * lane_h
        if index > 1:
            elements.append(box(f'lane {index} rule', 'line', LEFT, y, WIDE, 0, colour='hair'))
        text, _s = _fit(lambda s: [para(run(lane['name'], 15 if s > 11.5 else 14 if s > 11 else 13, 'p1', True), after=1), para(run(lane['why'], s), leading=1.02)], name_w, lane_h - 0.1, (13, BODY, 12, 11.5, 11))
        elements += [words(f'lane {index} rank', LEFT, y, rank_w, lane_h, para(run(str(index), 24, 'accentText' if index == 1 else 'p2', True)), anchor='middle'), words(f'lane {index}', name_x, y, name_w, lane_h, *text, anchor='middle')]
        start, end = lane['span']
        bar_x, bar_w = track_x + start * phase + 0.04, (end - start) * phase - 0.08
        effect = [para(run(lane['effect'], LABEL, 'ink'), leading=1.0)]
        text_w = max(bar_w, min(track_w, phase * 2) - 0.08)
        text_x = min(bar_x, track_x + track_w - text_w - 0.02)
        text_h = height_of(effect, text_w)
        by = y + (lane_h - 0.2 - 0.07 - text_h) / 2
        elements += [box(f'lane {index} bar', 'shape', bar_x, by, bar_w, 0.2, form='step', point=0.45, fill='accent' if index == 1 else 'p2'),
                     box(f'lane {index} effect', 'shape', text_x, by + 0.27, text_w, text_h + 0.02, fill='paper', inset=0, paras=effect, text=lane['effect'], **({'over': round(text_h + 0.3 - lane_h, 3)} if text_h + 0.3 > lane_h else {}))]
        if lane.get('needs'):
            paras, _s = _fit(lambda s: [para(run(lane['needs'], s), leading=1.02)], needs_w, lane_h - 0.1, (12, 11.5, 11))
            elements.append(words(f'lane {index} needs', needs_x, y, needs_w, lane_h, *paras, anchor='middle'))
        elif needs:
            elements.append(words(f'lane {index} needs', needs_x, y, needs_w, lane_h, para(run('Nothing first', 12, 'grey')), anchor='middle'))
        if lane.get('worth'):
            value, basis = lane['worth']
            elements.append(words(f'lane {index} worth', worth_x, y, worth_w, lane_h, para(run(value, 22, 'accentText' if index == 1 else 'p1', True), leading=0.95), para(run(basis, NOTE, 'grey'), leading=1.0), anchor='middle'))
    return elements


# ---- pages without figures of their own -----------------------------------------------------------------------------------------------

PHOTO = (4.95, HEIGHT)  # the room of a page's leading photo


def photo(page):
    """Image-led. The company's own picture runs to three edges of the page; the points stand beside it."""
    w = PHOTO[0]
    left_side = page.get('side') == 'right'
    px, x = (0, w + 0.5) if left_side else (WIDTH - w, LEFT)
    text_w = (RIGHT - x) if left_side else (WIDTH - w - 0.5 - LEFT)
    top = TOP if title_box(page['title'], None, text_w)[1] > 1 else TOP - ONE_LINE
    elements = [box('photo', 'photo', px, 0, w, 6.95 if left_side else HEIGHT, picture=page['picture'])] + head({**page, 'logo': None}, x, text_w)
    if page.get('caption'):
        elements.append(box('photo caption', 'shape', px, 0, 1.5, 0.28, fill='paper', inset=0.1, paras=[para(run(page['caption'], NOTE, 'grey'))], text=page['caption']))
    found, foot = _takeaway(page, x, text_w)
    return elements + found + _flow_rows('point', page['points'], x, top, text_w, foot - top)


def ledger(page):
    """Table-led. A comparison across the whole page: the first column names, the others argue."""
    top = top_of(page)
    elements, foot = _takeaway(page)
    columns, rows = page['columns'], page['rows']
    count = len(columns)
    widths = {2: (0.32, 0.68), 3: (0.25, 0.36, 0.39), 4: (0.2, 0.26, 0.27, 0.27)}.get(count, (1 / count,) * count)
    room = foot - top
    for size in (14, 13, BODY, 12, 11.5, 11):
        cells = [[run(c, size, 'p1' if i == 0 else 'ink', i == 0) for i, c in enumerate(row)] for row in rows]
        grid = ex.table('ledger', LEFT, top, WIDE, room, [{'label': c, 'w': w} for c, w in zip(columns, widths)], cells, sizes=(size,), most=0.86)
        if not grid['over']:
            break
    grid['headSize'] = LABEL
    return head(page) + elements + [grid]


def exhibit(page):
    """One chart leads; what it means stands beside it. Shares are ranked bars, so parts are compared on one line."""
    top = top_of(page)
    chart, points = page['chart'], page.get('points') or []
    elements, foot = _takeaway(page)
    left_w = 6.9 if points else WIDE
    x0, x1 = (LEFT, LEFT + left_w + 0.5) if page.get('side') != 'right' else (RIGHT - left_w, LEFT)
    found, (x, y, w, h) = ex.framed('chart', x0, top, left_w, foot - top, chart['heading'], chart['unit'], chart['source'])
    values = [v for _n, v in chart['items']]
    if len(values) == 2 and chart.get('whole'):  # two parts of a whole: one bar split between them
        elements += found + [e for e in ex.split_bar('chart', x, y + 0.2, w, [(n, v, c) for (n, v), c in zip(chart['items'], ('p1', 'accent'))], h=min(1.5, h * 0.44), size=13)]
    else:
        lead = max(range(len(values)), key=lambda i: values[i])
        bar_h = min(h, 1.25 * len(values))
        elements += found + ex.ranked_bars('chart', x, y + 0.05, w, bar_h - 0.05, [(n, v, 'accent' if i == lead else 'p1') for i, (n, v) in enumerate(chart['items'])], fmt=chart['format'],
                                           label_share=0.36, gap=40, size=12, low=min(0, *values) * 1.3)
    return head(page) + elements + (_flow_rows('point', points, x1, top, WIDE - left_w - 0.5, foot - top) if points else [])


def _panel(name, p, x, y, w, h):
    """One small exhibit in its frame: ranked bars, a split bar, a short waterfall, a curve in columns, advertising by channel, or
    dated milestones. A finding, when it has one, closes it in one line."""
    elements, (ix, iy, iw, ih) = ex.framed(name, x, y, w, h, p['heading'], p.get('unit', ''), p.get('source', ''))
    if p.get('finding'):
        text = [para(run(p['finding'], 12, 'p1', True), leading=1.0)]
        need = height_of(text, iw) + 0.06
        elements.append(words(f'{name} finding', ix, iy + ih - need, iw, need, *text, anchor='bottom'))
        ih -= need + 0.04
    kind = p['kind']
    if kind == 'split':
        elements += ex.split_bar(name, ix, iy + 0.1, iw, [(n, v, c) for (n, v), c in zip(p['items'], ('p1', 'p3'))], h=min(0.85, ih * 0.4), size=LABEL)
    elif kind == 'bars':
        items = p['items']
        lead = next((i for i, (n, _v) in enumerate(items) if n == p.get('lead')), max(range(len(items)), key=lambda i: items[i][1]))
        bar = min(ih - 0.04, 0.92 * len(items))
        elements += ex.ranked_bars(name, ix, iy + 0.04, iw, bar, [(n, v, 'accent' if i == lead else 'p1') for i, (n, v) in enumerate(items)], fmt=p['format'], label_share=0.4 if iw < 4.6 else 0.36, gap=42)
    elif kind == 'steps':
        elements += ex.waterfall(name, ix, iy, iw, ih, p['steps'], p['format'], p['labels'])
    elif kind == 'curve':
        values = [v for _n, v in p['items']]
        elements.append(box(f'{name} chart', 'graph', ix, iy, iw, ih, kind='column', categories=[n for n, _v in p['items']], gap=45, top=max(values) * 1.2, format=p['format'], size=LABEL, labelSize=13,
                            series=[{'name': p['heading'], 'values': values, 'fill': ['p1'] + ['p2'] * (len(values) - 2) + ['accent']}]))
    elif kind == 'figures':
        step = min(1.35, ih / len(p['items']))
        for n, (value, label, basis) in enumerate(p['items'], start=1):
            if n > 1:
                elements.append(box(f'{name} rule {n}', 'line', ix, iy + (n - 1) * step, iw, 0, colour='hair'))
            elements.append(words(f'{name} figure {n}', ix, iy + (n - 1) * step, iw, step, para(run(value, 26, 'accentText' if n == 1 else 'p1', True), leading=0.92), para(run(label, 12, 'ink', True)),
                                  para(run(basis, NOTE, 'grey'), leading=0.98), anchor='middle'))
    elif kind == 'table':
        columns = [{'label': c, 'w': 1.7 if not i else 1.1, 'align': 'left' if not i else 'right'} for i, c in enumerate(p['columns'])]
        elements.append(ex.table(name, ix, iy, iw, ih, columns, p['rows'], sizes=(12.5, 12, 11.5, 11, NOTE), most=0.5, strong=p.get('strong') or ()))
    elif kind == 'media':
        rows = p['rows']
        grid = ex.table(name, ix, iy, iw, ih, [{'label': 'Channel', 'w': 1.5}, {'label': 'Share of spend', 'w': 1.6}, {'label': 'Sales per dollar', 'w': 1.6}], [[run(r['name'], 12, 'p1', True), '', ''] for r in rows], most=0.6)
        best = max(range(len(rows)), key=lambda i: rows[i]['return'])
        elements += [grid] + ex.table_bars(f'{name} spend', grid, 1, [r['spend'] for r in rows], max(r['spend'] for r in rows), 'p2')
        elements += ex.table_bars(f'{name} return', grid, 2, [r['return'] for r in rows], max(r['return'] for r in rows), ['accent' if i == best else 'p1' for i in range(len(rows))], texts=[f"{r['return']:.1f}x" for r in rows])
    elif kind == 'history':
        step = min(0.72, ih / len(p['items']))
        elements.append(box(f'{name} spine', 'line', ix + 0.72, iy + step / 2, 0, step * (len(p['items']) - 1), colour='p3', weight=1.5))
        for n, (when, what) in enumerate(p['items'], start=1):
            cy = iy + (n - 0.5) * step
            text, _s = _fit(lambda s: [para(run(what, s), leading=0.98)], iw - 0.98, step - 0.02, (12.5, 12, 11.5, 11))
            elements += [box(f'{name} mark {n}', 'shape', ix + 0.665, cy - 0.055, 0.11, 0.11, fill='accent' if n == len(p['items']) else 'p1', form='oval'),
                         words(f'{name} year {n}', ix, cy - step / 2, 0.6, step, para(run(when, 13, 'p1', True)), anchor='middle'), words(f'{name} event {n}', ix + 0.94, cy - step / 2, iw - 0.98, step, *text, anchor='middle')]
    return elements


def panels(page):
    """Diagram-led. Two or three exhibits of one subject side by side, with what they mean for a buyer in a few points under them; a
    single exhibit leads with the points beside it."""
    top = top_of(page)
    found, points, figures = page['panels'], page.get('points') or [], page.get('figures') or []
    elements, foot = _takeaway(page)
    if figures:
        step = WIDE / len(figures)
        for n, (value, label, note) in enumerate(figures):
            elements.append(words(f'metric {n + 1}', LEFT + n * step, top, step - 0.2, 0.92, para(run(value, 26, 'accentText' if not n else 'p1', True), leading=0.92), para(run(label, 12, 'ink', True), *([run(f'   {note}', NOTE, 'grey')] if note else []))))
        top += 1.02
    if len(found) == 1:
        left_w = 7.1 if points else WIDE
        x0, x1 = (LEFT, LEFT + left_w + 0.5) if page.get('side') != 'right' else (RIGHT - left_w, LEFT)
        elements += _panel('panel 1', found[0], x0, top, left_w, foot - top)
        return head(page) + elements + (_flow_rows('point', points, x1, top, WIDE - left_w - 0.5, foot - top, most=0.9) if points else [])
    gap = 0.5
    weight = [1.3 if p['kind'] == 'media' else 1.15 if p['kind'] in ('steps', 'history') else 1.0 for p in found]
    unit = (WIDE - gap * (len(found) - 1)) / sum(weight)
    below, size = 0, 11
    if points:
        cell = (WIDE - 0.4 * (len(points) - 1)) / len(points)
        for size in (13, BODY, 12, 11.5, 11):
            below = max(height_of([para(run(p['title'], size + 1.5, bold=True), after=2), para(run(p['text'], size), leading=1.02)], cell) for p in points) + 0.18
            if below <= 1.55:
                break
    x, high = LEFT, foot - top - (below + 0.2 if points else 0)
    for n, (p, share) in enumerate(zip(found, weight), start=1):
        elements += _panel(f'panel {n}', p, x, top, unit * share, high)
        x += unit * share + gap
    for n, p in enumerate(points):
        px, py = LEFT + n * (cell + 0.4), foot - below
        elements += [box(f'point {n + 1} rule', 'line', px, py, cell, 0, colour='hair'),
                     words(f'point {n + 1}', px, py + 0.1, cell, below - 0.1, para(run(p['title'], size + 1.5, 'p1', True), after=2), para(run(p['text'], size), leading=1.02))]
    if points and high < 2.5:  # the exhibits would be too low to read
        elements.append(words('panels', LEFT, top, 1, 0.1, para(run('x' * 40, 11)), over=1))
    return head(page) + elements


def rail(page):
    """Editorial. The page's figures stand one under the other in a dark rail; what they mean runs beside them."""
    top = top_of(page)
    figures, points = page['figures'][:5], page['points']
    w = 3.55
    right = page.get('side') == 'right'
    rx, x = (WIDTH - w, LEFT) if right else (0, w + 0.5)
    text_w = (WIDTH - w - 0.5 - LEFT) if right else (RIGHT - x)
    top = TOP if title_box(page['title'], None, text_w)[1] > 1 else TOP - ONE_LINE
    elements = [box('rail', 'shape', rx, 0, w + (0.02 if right else 0), HEIGHT, fill='field')] + head({**page, 'logo': None}, x, text_w)
    step = 6.1 / len(figures)
    inner_x, inner_w = rx + (0.4 if right else LEFT), w - 0.4 - (0.35 if right else LEFT - 0.1)
    for index, (value, label, note) in enumerate(figures):
        y = 0.45 + index * step
        if index:
            elements.append(box(f'rail rule {index}', 'line', inner_x, y, inner_w, 0, colour='p2'))
        size = 34 if len(value) < 8 else 26 if len(value) < 12 else 20
        elements.append(words(f'rail figure {index + 1}', inner_x, y, inner_w, step, para(run(value, size, 'white', True), leading=0.92), para(run(label, 13, 'white', True), leading=0.98),
                              *([para(run(note, NOTE, 'fieldSoft'))] if note else []), anchor='middle'))
    found, foot = _takeaway(page, x, text_w)
    return elements + found + _flow_rows('point', points, x, top, text_w, foot - top)


def metrics(page):
    """Table-led. The operating figures of the business as a grid under hairlines, with what they say below."""
    top = top_of(page)
    figures, points = page['figures'][:8], page.get('points') or []
    elements, foot = _takeaway(page)
    per_row = 4 if len(figures) != 6 and len(figures) != 3 else 3
    lines = (len(figures) + per_row - 1) // per_row
    cell_w = WIDE / per_row
    cell_h = min(1.4, (foot - top) * (0.58 if points else 1) / lines)
    for index, (value, label, note) in enumerate(figures):
        x, y = LEFT + (index % per_row) * cell_w, top + (index // per_row) * cell_h
        if index % per_row == 0:
            elements.append(box(f'metrics rule {index // per_row + 1}', 'line', LEFT, y, WIDE, 0, colour='p1' if index == 0 else 'hair', weight=1.0 if index == 0 else 0.75))
        elif index % per_row:
            elements.append(box(f'metrics edge {index}', 'line', x - 0.12, y + 0.16, 0, cell_h - 0.32, colour='hair'))
        elements.append(words(f'metric {index + 1}', x, y, cell_w - 0.24, cell_h, para(run(value, 28 if len(value) < 9 else 22, 'accentText' if index == 0 else 'p1', True), leading=0.92),
                              para(run(label, BODY, 'ink', True)), *([para(run(note, NOTE, 'grey'))] if note else []), anchor='middle'))
    if points and page.get('worth'):  # the figures, then the chart that weighs two of them, with the points beside it
        y, worth, left_w = top + lines * cell_h + 0.14, page['worth'], 5.9
        found, (cx, cy, cw, ch) = ex.framed('worth', LEFT, y, left_w, foot - y, worth['heading'], worth['unit'], worth['source'])
        elements += found + ex.ranked_bars('worth', cx, cy + 0.02, cw, ch - 0.55, worth['items'], fmt=worth['format'], label_share=0.3, gap=38, size=12)
        elements.append(words('worth finding', cx, cy + ch - 0.48, cw, 0.44, para(run(worth['figure'], 20, 'accentText', True), run(f"  {worth['finding']}", 12)), anchor='middle'))
        elements += _flow_rows('point', points, LEFT + left_w + 0.5, y, WIDE - left_w - 0.5, foot - y, sizes=(13, BODY, 12, 11.5, 11))
    elif points:
        y = top + lines * cell_h + 0.12
        gap = 0.4
        cell = (WIDE - gap * (len(points) - 1)) / len(points)
        for index, point in enumerate(points):
            x = LEFT + index * (cell + gap)
            text, _s = _fit(lambda s: [para(run(point['title'], s + 1.5, 'p1', True), after=3), para(run(point['text'], s), leading=1.02)], cell, foot - y - 0.12, (13, BODY, 12, 11.5, 11))
            elements += [box(f'point {index + 1} rule', 'line', x, y, cell, 0, colour='p1', weight=1.0), words(f'point {index + 1}', x, y + 0.12, cell, foot - y - 0.12, *text)]
    return head(page) + elements


def rows(page):
    """Table-led. Titled points across the page, title beside text."""
    top = top_of(page)
    elements, foot = _takeaway(page)
    return head(page) + [box('rows rule', 'line', LEFT, top, WIDE, 0, colour='p1', weight=1.0)] + elements + _flow_rows('point', page['points'], LEFT, top, WIDE, foot - top, title_w=3.6)


def columns(page):
    """Points side by side under one rule, two rows of them when there are more than three."""
    top = top_of(page)
    elements, foot = _takeaway(page)
    points = page['points']
    per_row = len(points) if len(points) <= 3 else 2 if len(points) == 4 else 3
    lines = (len(points) + per_row - 1) // per_row
    gap = 0.45
    cell_h = (foot - top - 0.2 * (lines - 1)) / lines
    size, found = 11, None
    for size in (18, 16, 15, 14, 13, BODY, 12, 11.5, 11):  # short points take larger type, not an empty page (D103)
        cells = []
        for start in range(0, len(points), per_row):
            row = points[start:start + per_row]
            cell_w = (WIDE - gap * (len(row) - 1)) / len(row) if len(points) > 1 else 8.8  # one text alone keeps a readable line
            cells += [(LEFT + i * (cell_w + gap), top + start // per_row * (cell_h + 0.2), cell_w, p) for i, p in enumerate(row)]
        found = [(x, y, w, ([para(run(p['title'], size + 2, 'p1', True), after=4)] if p['title'] else []) + [para(run(p['text'], size), leading=1.04)]) for x, y, w, p in cells]
        if all(height_of(paras, w) <= cell_h - 0.16 for _x, _y, w, paras in found):
            break
    for index, (x, y, w, paras) in enumerate(found, start=1):
        elements += [box(f'column {index} rule', 'line', x, y, w, 0, colour='p1', weight=1.0), words(f'column {index}', x, y + 0.14, w, cell_h - 0.14, *paras)]
    return head(page) + elements


# ---- the document's own pages ------------------------------------------------------------------------------------------------------------

def notice(page):
    """The Important Notice: titled paragraphs in two columns."""
    top = TOP - ONE_LINE
    gap = 0.55
    w = (WIDE - gap) / 2
    items = page['items']
    room = BOTTOM - top
    for size in (15, 14, 13, BODY, 12, 11.5, 11, 10.5, NOTE):
        blocks = [([para(run(i['title'], size + 1, 'p1', True), after=2)] if i.get('title') else []) + [para(run(i['text'], size), leading=1.04)] for i in items]
        tall = [height_of(b, w) + 0.22 for b in blocks]
        half, used = sum(tall) / 2, 0.0
        split = len(blocks)
        for index, height in enumerate(tall):
            if used >= half - 0.01 or used + height > room:
                split = index
                break
            used += height
        if sum(tall[:split]) <= room and sum(tall[split:]) <= room:
            break
    elements = []
    for part, x in ((range(split), LEFT), (range(split, len(blocks)), LEFT + w + gap)):
        y = top
        for index in part:
            elements += [box(f'notice {index + 1} rule', 'line', x, y, w, 0, colour='hair'), words(f'notice {index + 1}', x, y + 0.1, w, tall[index] - 0.1, *blocks[index])]
            y += tall[index]
    return head(page) + elements


def contents(page):
    """Editorial. The document's parts with their pages, and each part's pages under it."""
    elements = _dark_column({'topic': page['topic'], 'title': page['title']}, [{'text': page['text']}] if page.get('text') else [])
    x = COLUMN + 0.5
    w = RIGHT - x
    entries = page['entries']
    room = BOTTOM - 0.42
    for size in (13, BODY, 12, 11, NOTE):
        tall = [0.42 + (height_of([para(run(', '.join(e['pages']), size))], w - 1.2) if e['pages'] else 0) for e in entries]
        if sum(tall) + 0.1 * len(entries) <= room:
            break
    spare = min(0.42, max(0.1, (room - sum(tall)) / len(entries)))
    y = 0.42
    for index, (entry, need) in enumerate(zip(entries, tall), start=1):
        if index > 1:
            elements.append(box(f'entry {index} rule', 'line', x, y, w, 0, colour='hair'))
        paras = [para(run(entry['name'], 16, 'p1', True), after=2)] + ([para(run(', '.join(entry['pages']), size, 'grey'))] if entry['pages'] else [])
        elements += [words(f'entry {index}', x, y, w - 1.1, need + spare, *paras, anchor='middle'),
                     words(f'entry {index} page', RIGHT - 1.0, y, 1.0, need + spare, para(run(str(entry['page']), 18, 'accentText', True), align='right'), anchor='middle')]
        y += need + spare
    return elements


def about(page):
    """The brokerage: what it does, and whom to ask."""
    top = TOP - ONE_LINE
    text_w = 7.0
    elements, x, w = head(page), LEFT, WIDE
    if page.get('text'):
        paras, _s = _fit(lambda s: [para(run(t, s), after=8, leading=1.05) for t in page['text']], text_w, BOTTOM - top, (15, 14, 13, BODY, 12, 11.5, 11, NOTE))
        elements.append(words('about text', LEFT, top, text_w, BOTTOM - top, *paras))
        x, w = LEFT + text_w + 0.55, WIDE - text_w - 0.55
    if page.get('mark'):
        elements.append(box('brokerage mark large', 'photo', x, top, min(w, 3.2), 0.95, picture=page['mark'], whole=True, align='left'))
        top += 1.2
    if page.get('contacts'):
        w = min(w, 7.0)
        found, (cx, cy, cw, ch) = ex.framed('contact', x, top, w, BOTTOM - top, 'Contact and next steps')
        elements += found + [ex.table('contact', cx, cy, cw, ch, [{'label': '', 'w': 0.24}, {'label': '', 'w': 0.76}], [[run(a, 12, 'grey'), run(b, 12, 'ink', True)] for a, b in page['contacts']], head=False, most=0.5)]
    return elements


DESIGNS = {'cover': cover, 'executive': executive, 'statement': statement, 'highlights': highlights, 'numbered': numbered, 'model': business_model, 'chain': chain, 'timeline': timeline,
           'portfolio': portfolio, 'market': market, 'operations': operations, 'media': media, 'performance': performance, 'drivers': drivers, 'bridge': bridge, 'pair': pair, 'schedule': schedule,
           'panels': panels, 'roadmap': roadmap, 'photo': photo, 'ledger': ledger, 'exhibit': exhibit, 'rail': rail, 'metrics': metrics, 'rows': rows, 'columns': columns, 'notice': notice, 'contents': contents, 'about': about}
DARK_LEFT = {'executive': COLUMN, 'statement': COLUMN, 'contents': COLUMN}  # designs whose footer starts on a dark column


def problems(elements):
    """What does not fit: [(element, what)]. Text past its box, a table taller than its room, anything off the page."""
    found = []
    for e in elements:
        if e['role'] in ('words', 'shape') and e.get('paras'):
            inner = e['w'] - (e.get('inset', 0.1) + 0.05 if e['role'] == 'shape' else 0)
            need = height_of(e['paras'], inner)
            if need > e['h'] + 0.06:
                found.append((e['name'], 'its text does not fit'))
        if e.get('over'):
            found.append((e['name'], 'its rows do not fit'))
        if e['role'] != 'free' and (min(e['x'], e['x'] + e['w']) < -0.02 or max(e['x'], e['x'] + e['w']) > WIDTH + 0.04 or min(e['y'], e['y'] + e['h']) < -0.02 or max(e['y'], e['y'] + e['h']) > HEIGHT + 0.02):
            found.append((e['name'], 'it is outside the page'))
    return found


def colliding(elements):
    """Two texts over each other: [(name, name)]. (Text on a panel, a bar or a chart belongs there.)"""
    boxes = []
    for e in elements:
        if e['role'] == 'words' and e.get('paras') and e['text'].strip():
            need = min(e['h'], height_of(e['paras'], e['w']))
            top = {'top': e['y'], 'middle': e['y'] + (e['h'] - need) / 2, 'bottom': e['y'] + e['h'] - need}[e.get('anchor', 'top')]
            widest = max(measure.text_width(line['runs'] and ''.join(r['text'] for r in line['runs']), max(r['size'] for r in line['runs']), all(r['bold'] for r in line['runs'])) for line in e['paras'])
            wide = min(e['w'], widest)
            align = e['paras'][0].get('align', 'left')
            left = {'left': e['x'], 'right': e['x'] + e['w'] - wide, 'center': e['x'] + (e['w'] - wide) / 2}[align]
            boxes.append((e['name'], left, top, left + wide, top + need))
    found = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if min(a[3], b[3]) - max(a[1], b[1]) > 0.06 and min(a[4], b[4]) - max(a[2], b[2]) > 0.06:
                found.append((a[0], b[0]))
    return found
