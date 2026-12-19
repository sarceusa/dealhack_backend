"""Editable 16:9 PowerPoint from CIM pages, plus the geometry plan used for deterministic layout checks (Track B3).

The deck: the cover (company name, the brand's logo, a picture), the brand's Important Notice, a contents slide and a
divider before each section (when the pages name two or more sections), the pages, and the brand's About Us before
the appendix. Each page is drawn in its layout: text (with a picture beside it when one is placed), key-figure tiles
with a chart, a table (continued on further slides when it is long), a chart, or the seller's questions and answers.
Tables, charts and tiles are native PowerPoint objects the broker can edit.

Layout is decided by code (the brand's colours and logo, fixed safe areas); the AI only writes text. Brokers do not
pick a theme: the SOW excludes broker-selectable OM themes. Text is set in Calibri with Cambria headings; the server
renders them with the metric-compatible Carlito and Caladea fonts, so line breaks match PowerPoint's. Chart series use
the validated categorical palette of the interview charts (a brand's dark primary colour reads as black in a chart).
"""
import io
import math
import re
from datetime import date
from pathlib import Path

from django.conf import settings
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_MARK
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.util import Inches, Pt

from dealhack.services.layout import validate_slide

from .blocks import CURRENCY_SYMBOLS, block_lines

WIDTH, HEIGHT = 13.333, 7.5
# Bump when the slides a given input produces change, so saving unchanged pages builds a new version.
RENDERER_VERSION = 'b5'
TEMPLATE_KEY = 'brand-16x9'
DEFAULT_THEME = {'primary': '142B4C', 'accent': 'C8A24A', 'text': '1D2433', 'muted': '6B7385', 'background': 'FFFFFF',
                 'heading': '', 'font': 'Calibri', 'headingFont': 'Cambria'}
THEME_COLOURS = ('primary', 'accent', 'text', 'muted', 'background', 'heading')
HEX = re.compile(r'^#?([0-9A-Fa-f]{6})$')
WHITE, LIGHT, GRID, AXIS = 'FFFFFF', 'F3F5F8', 'E7E7E7', 'C2C2C2'
SERIES = ('257DE0', 'F47230', '00B894', 'F2A600', 'EE7FAC', '008A17', '6A4CE2', 'EC4647')  # interviews.charts.PALETTE
MAX_SLICES, MAX_MARKERS = 8, 8
APPENDIX = 'Appendix'  # collateral.outline.APPENDIX: About Us goes before it

# Geometry (inches). Content sits between TOP and BOTTOM; the footer below.
LEFT, CONTENT_W = 0.6, 12.1
TOP, BOTTOM = 1.55, 6.75
EYEBROW = (0.6, 0.3, 12.1, 0.32)
TITLE_UNDER_EYEBROW = (0.6, 0.62, 12.1, 0.83)
TITLE_ALONE = (0.6, 0.45, 12.1, 0.9)
FOOTER_Y, FOOTER_H = 6.85, 0.35
FOOTER_LOGO = (11.5, 6.84, 1.2, 0.36)
# Picture slots. The cover picture fills the right panel edge to edge (outside the text safe area on purpose, so it is
# not a checked element); a page picture sits beside a narrower body.
COVER_PICTURE = {'x': 0, 'y': 0, 'w': WIDTH, 'h': HEIGHT}  # full bleed, under the brand panel
COVER_PANEL_W = 7.6  # the see-through brand panel over the cover photo, holding the text
COVER_PANEL_ALPHA = 86  # percent opacity of that panel
PAGE_PICTURE = {'x': 8.3, 'y': TOP, 'w': 4.4, 'h': BOTTOM - TOP}
PICTURED_BODY_W = 7.4  # a text page's body beside its picture
PICTURE_LAYOUTS = ('text', 'text-image', 'notice', 'contents')
# The Executive Summary's company snapshot: a two-column table beside the text.
SNAPSHOT_BODY_W = 7.2
SNAPSHOT_X = LEFT + SNAPSHOT_BODY_W + 0.4
SNAPSHOT_W = LEFT + CONTENT_W - SNAPSHOT_X
SNAPSHOT_WIDTHS = (1.75, SNAPSHOT_W - 1.75)
MAX_SNAPSHOT = 9
# Numbered point cards (Key Investment Highlights, Growth Opportunities): up to six, two or three to a row.
MAX_POINTS, POINT_GAP = 6, 0.22
POINT_TEXT_SIZES = (14, 13, 12, 11)
# A text page's takeaway line (page['headline']) sits between the title and the body, in the body's column.
HEADLINE_SIZE, HEADLINE_GAP = 16, 0.12
LONG_WORD = re.compile(r'\S{24,}')
NUMBER_CELL = re.compile(r'^[(\-−+]?[$€£]?\s?\d[\d,.]*\s?[%KMBkmb]?\)?$|^—$|^n/a$')


def _rgb(hex_value):
    return RGBColor.from_string(hex_value.lstrip('#').upper())


def _luminance(hex_value):
    """WCAG relative luminance of a #RRGGBB colour."""
    channels = []
    for index in (0, 2, 4):
        c = int(hex_value[index:index + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(first, second):
    """WCAG contrast ratio of two #RRGGBB colours (1 to 21)."""
    a, b = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def _mix(first, second, share):
    """`first` moved `share` (0..1) of the way to `second`."""
    return ''.join(f'{round(int(first[i:i + 2], 16) * (1 - share) + int(second[i:i + 2], 16) * share):02X}' for i in (0, 2, 4))


def finish_theme(theme):
    """Derived colours so every text reads on the brand background (D79): a dark background gets light text, the
    accent for headings, and slightly lighter panels; a light one keeps the brand's text colours. A colour that does
    not read on the background is replaced."""
    theme = dict(theme)
    background = theme['background']
    dark = _luminance(background) < 0.2
    if dark:
        if contrast(theme['text'], background) < 7:
            theme['text'] = 'ECEEF2'
        if contrast(theme['muted'], background) < 4.5:
            theme['muted'] = 'A9B1BD'
        heading = theme.get('heading') or theme['accent']
        if contrast(heading, background) < 4.5:
            heading = theme['accent'] if contrast(theme['accent'], background) >= 4.5 else 'FFFFFF'
        theme.update(heading=heading, panel=_mix(background, 'FFFFFF', 0.08), band=_mix(background, 'FFFFFF', 0.04),
                     grid=_mix(background, 'FFFFFF', 0.22), headerFill=theme['accent'],
                     headerText=background if contrast(background, theme['accent']) >= 4.5 else 'FFFFFF')
    else:
        if contrast(theme['text'], background) < 7:
            theme['text'] = '1D2433'
        if contrast(theme['muted'], background) < 4.5:
            theme['muted'] = '5B6372'
        heading = theme.get('heading') or theme['primary']
        if contrast(heading, background) < 4.5:
            heading = theme['primary'] if contrast(theme['primary'], background) >= 4.5 else '1D2433'
        theme.update(heading=heading, panel=LIGHT if background == WHITE else _mix(background, '000000', 0.05),
                     band=LIGHT if background == WHITE else _mix(background, '000000', 0.03), grid=GRID,
                     headerFill=theme['primary'], headerText=WHITE)
    theme['dark'] = dark
    return theme


def theme_for(organization):
    """The brand's CIM look: the owner console's theme (writing_rules['cimTheme']), over the older
    listing_rules['cim_theme'], over the defaults, then the derived colours (finish_theme). Only valid #RRGGBB colours
    are taken. `background` is the colour of every slide; `heading` the titles' colour."""
    theme = dict(DEFAULT_THEME)
    for source in ((organization.listing_rules or {}).get('cim_theme'), (organization.writing_rules or {}).get('cimTheme')):
        for key in THEME_COLOURS:
            match = HEX.match(str((source or {}).get(key) or ''))
            if match:
                theme[key] = match.group(1).upper()
    return finish_theme(theme)


def brand_for(organization):
    """The brand's own CIM content from the owner console: Important Notice and About Us text, and the logo
    ({'notice', 'about', 'name', 'logo': bytes | None, 'logoSize': (w, h) | None})."""
    rules = organization.writing_rules or {}
    brand = {'name': organization.name, 'notice': str(rules.get('cimNotice') or '').strip(),
             'about': str(rules.get('cimAbout') or '').strip(), 'logo': None, 'logoSize': None}
    if organization.logo_key:
        try:
            data = (Path(settings.PRIVATE_MEDIA_ROOT) / organization.logo_key).read_bytes()
            with Image.open(io.BytesIO(data)) as image:
                brand['logo'], brand['logoSize'] = data, image.size
        except (OSError, ValueError):
            pass
    return brand


def brand_problems(brand):
    """The brand content a CIM is missing (each a waivable Major finding)."""
    problems = []
    if not brand['notice']:
        problems.append('The brand has no Important Notice text, so the CIM has no Important Notice page. The owner adds '
                        'it in Owner → Brands → CIM text.')
    if not brand['about']:
        problems.append('The brand has no About Us text, so the CIM has no About Us page. The owner adds it in '
                        'Owner → Brands → CIM text.')
    return problems


def page_text(page):
    """The page's headline and body followed by its blocks as plain text."""
    parts = [page.get('headline') or '', page.get('body') or '']
    if page.get('snapshot'):
        parts.append('\n'.join(f'{label}: {value}' for label, value in page['snapshot']))
    if page.get('sources_note'):
        parts.append(page['sources_note'])
    for block in page.get('blocks') or []:
        parts.append('\n'.join(block_lines(block)))
    return '\n\n'.join(p for p in parts if p.strip())


# ---- text measures (estimates: Calibri averages about half an em a character) -------------------

def _per_line(width, size):
    return max(1, int((width - 0.2) * 144 / size * 0.92))


def _line_count(text, width, size):
    per_line = _per_line(width, size)
    return sum(max(1, math.ceil(len(part) / per_line)) for part in str(text).split('\n'))


def _text_height(text, width, size, spacing=1.2):
    return _line_count(text, width, size) * size * spacing / 72 + 0.1


def _fit_size(text, width, height, sizes):
    """The largest of `sizes` at which the text fits the box (the smallest when none does)."""
    for size in sizes:
        if _text_height(text, width, size) <= height:
            return size
    return sizes[-1]


def _box(name, role, rect, **extra):
    x, y, w, h = rect
    return {'name': name, 'role': role, 'x': round(x, 3), 'y': round(y, 3), 'w': round(w, 3), 'h': round(h, 3), **extra}


def _fit_picture(size, box_w, box_h):
    """(w, h) of a picture of `size` pixels scaled to fit the box, keeping its shape."""
    if not size or not size[0] or not size[1]:
        return box_w, box_h
    ratio = size[0] / size[1]
    return (box_w, box_w / ratio) if box_w / ratio <= box_h else (box_h * ratio, box_h)


# ---- slide plans ---------------------------------------------------------------------------------

TITLE_SIZES = (26, 24, 22, 20)  # a long title (an appendix page's "(continued)" parts) shrinks until it fits its box


def caps_measure(text):
    """Text as wide as `text` set in small capitals (about 15% wider than lower case), for the fit estimates."""
    text = str(text)
    return text + 'n' * math.ceil(sum(1 for c in text if c.islower()) * 0.15)


def _heading(name, page, title):
    """The section label (eyebrow) and the title of a content slide: the title in small capitals, the brand's
    heading colour."""
    section = (page or {}).get('section')
    if not section:
        size = _fit_size(caps_measure(title), TITLE_ALONE[2], TITLE_ALONE[3], TITLE_SIZES)
        return [_box(f'{name} title', 'text', TITLE_ALONE, text=title, size=size, heading=True, bold=True, color='heading',
                     caps=True)]
    size = _fit_size(caps_measure(title), TITLE_UNDER_EYEBROW[2], TITLE_UNDER_EYEBROW[3], TITLE_SIZES)
    return [_box(f'{name} section', 'text', EYEBROW, text=section.upper(), size=11, bold=True, color='accent'),
            _box(f'{name} title', 'text', TITLE_UNDER_EYEBROW, text=title, size=size, heading=True, bold=True,
                 color='heading', caps=True)]


def _body(name, rect, text, sizes=(16, 15, 14, 13, 12, 11)):
    size = _fit_size(text, rect[2], rect[3], sizes)
    return _box(f'{name} body', 'text', rect, text=text, size=size, color='text', justify=True)


def body_room(headline='', pictured=False, snapshot=False):
    """(width, height) in inches of a text page's body: narrower beside a picture or the company snapshot, shorter
    under a headline. The AI writer checks its text against this room (collateral.writer)."""
    width = SNAPSHOT_BODY_W if snapshot else PICTURED_BODY_W if pictured else CONTENT_W
    top = TOP + (_text_height(headline, width, HEADLINE_SIZE) + HEADLINE_GAP if headline else 0)
    return width, BOTTOM - top


def fits(text, width, height, size):
    """True when the text fits the box at `size` points (the renderer's own estimate)."""
    return _text_height(text, width, size) <= height


def _layout(page):
    """The page's drawing layout: its own when its blocks allow it, otherwise inferred from the blocks."""
    layout = page.get('layout') or ''
    types = [b['type'] for b in page.get('blocks') or []]
    if layout == 'divider':
        return 'divider'
    if layout == 'qa' or 'qa' in types:
        return 'qa'
    for kind in ('kpis', 'table', 'chart'):
        if layout == kind and kind in types:
            return kind
    if not layout:
        for kind in ('kpis', 'table', 'chart'):
            if kind in types:
                return kind
    return 'text'


def _column_widths(columns, rows, limit=CONTENT_W, least=8.5):
    longest = [max([len(columns[c])] + [len(row[c]) for row in rows]) for c in range(len(columns))]
    widths = [min(max(1.0, n * 0.09 + 0.35), 5.0) for n in longest]
    total = sum(widths)
    scale = limit / total if total > limit else least / total if total < least else 1
    return [w * scale for w in widths]


def _row_height(cells, widths, size=11):
    lines = max(_line_count(cell, w + 0.04, size) for cell, w in zip(cells, widths))
    return max(0.3, 0.12 + lines * size * 1.2 / 72)


def _table_slides(name, page, title, block, intro, first_slide):
    """Slides for one table: the first under the page's title (with `intro` text beside or above it), the rest
    "(continued)" with the header row again."""
    columns, rows = block['columns'], block['rows']
    widths = _column_widths(columns, rows)
    table_w = sum(widths)
    header = _row_height(columns, widths)
    heights = [_row_height(row, widths) for row in rows]
    caption = block.get('title') or ''
    slides, start, part = [], 0, 0
    while True:
        elements = _heading(f'{name} slide {part + 1}', page, title if part == 0 and first_slide else f'{title} (continued)')
        y = TOP
        right = LEFT + table_w + 0.4
        if part == 0 and intro:
            if table_w <= 7.6 and CONTENT_W - table_w - 0.4 >= 3.4:
                elements.append(_body(name, (right, TOP, LEFT + CONTENT_W - right, BOTTOM - TOP), intro, (13, 12, 11)))
            else:
                height = min(1.4, _text_height(intro, CONTENT_W, 12))
                elements.append(_body(name, (LEFT, TOP, CONTENT_W, height), intro, (12, 11)))
                y = TOP + height + 0.15
        if caption:
            elements.append(_box(f'{name} table title', 'text', (LEFT, y, table_w, 0.36),
                                 text=caption if part == 0 else f'{caption} (continued)', size=12, bold=True, color='text'))
            y += 0.4
        room, used, end = BOTTOM - y, header, start
        while end < len(rows) and (end == start or used + heights[end] <= room):
            used += heights[end]
            end += 1
        elements.append(_box(f'{name} table', 'table', (LEFT, y, table_w, used), columns=columns, rows=rows[start:end],
                             widths=widths, heights=[header] + heights[start:end]))
        slides.append(elements)
        if end >= len(rows):
            return slides
        start, part = end, part + 1


def _table_size(block):
    """(widths, header height, row heights, caption height) of a table block drawn at full content width."""
    widths = _column_widths(block['columns'], block['rows'])
    return (widths, _row_height(block['columns'], widths), [_row_height(row, widths) for row in block['rows']],
            0.4 if block.get('title') else 0.0)


def _qa_slides(name, page, title):
    """The seller's questions and answers, in order, filling each slide; an answer too long for one slide continues
    on the next. A table answer (table or chart) sits where it falls when it fits what is left of the slide, or else
    starts the next slide; a table longer than a whole slide gets slides of its own, its header row repeated."""
    width, q_size, a_size, gap = CONTENT_W, 12, 11, 0.14
    slides, current, used = [], [], 0.0
    intro = '\n\n'.join(p.strip() for p in (page.get('headline') or '', page.get('body') or '') if p.strip())
    room = BOTTOM - TOP

    def flush():
        nonlocal current, used
        if current:
            slides.append(('qa', current))
        current, used = [], 0.0

    def text(entry_text):
        nonlocal used
        height = _text_height(entry_text, width, a_size) + gap
        current.append(('intro', entry_text, height))
        used += height

    if intro:
        text(intro)
    for block in page.get('blocks') or []:
        if block['type'] == 'table':
            widths, header, heights, caption = _table_size(block)
            height = caption + header + sum(heights) + gap
            if used + height > room:
                flush()
            if height <= room:
                current.append(('table', block, height))
                used += height
            else:
                slides.append(('table', block))
            continue
        if block['type'] != 'qa':
            lines = '\n'.join(block_lines(block))
            if lines:
                text(lines)
            continue
        for item in block['items']:
            question, words = item['question'], item['answer'].split(' ')
            continued = False
            while words:
                q_height = _text_height(question + (' (continued)' if continued else ''), width, q_size)
                if used + q_height + _text_height(' '.join(words[:12]), width, a_size) > room and current:
                    flush()
                take = len(words)
                while take > 1 and used + q_height + _text_height(' '.join(words[:take]), width, a_size) > room:
                    take = max(1, int(take * 0.8))
                answer = ' '.join(words[:take])
                height = q_height + _text_height(answer, width, a_size) + gap
                current.append(('pair', question + (' (continued)' if continued else ''), answer, height))
                used += height
                words, continued = words[take:], True
                if words:
                    flush()
    flush()
    out = []
    for kind, content in slides:
        heading = title if not out else f'{title} (continued)'
        part = f'{name} part {len(out) + 1}'
        if kind == 'table':
            out += _table_slides(part, page, heading, content, '', True)
            continue
        elements = _heading(part, page, heading)
        y, run = TOP, []
        groups = []  # runs of question/answer text, and tables, top to bottom
        for entry in content:
            if entry[0] == 'table':
                if run:
                    groups.append(('text', run))
                    run = []
                groups.append(('table', entry))
            else:
                run.append(entry)
        if run:
            groups.append(('text', run))
        for index, (kind_, group) in enumerate(groups):
            if kind_ == 'text':
                last = index == len(groups) - 1
                height = BOTTOM - y if last else sum(entry[-1] for entry in group)
                body = '\n'.join(e[1] if e[0] == 'intro' else f'{e[1]}\n{e[2]}' for e in group)
                label = f'{part} answers' + (f' {index + 1}' if index else '')
                elements.append(_box(label, 'qa', (LEFT, y, width, height), text=body,
                                     entries=[e[:-1] for e in group], size=a_size))
                y += height
                continue
            block, height = group[1], group[2]
            widths, header, heights, caption = _table_size(block)
            if caption:
                elements.append(_box(f'{part} table {index + 1} title', 'text', (LEFT, y, sum(widths), 0.36),
                                     text=block['title'], size=12, bold=True, color='text'))
            elements.append(_box(f'{part} table {index + 1}', 'table', (LEFT, y + caption, sum(widths), header + sum(heights)),
                                 columns=block['columns'], rows=block['rows'], widths=widths, heights=[header] + heights))
            y += height
        out.append(elements)
    return out


def _point_grid(count, top):
    """[(x, y, w, h)] of `count` point cards between `top` and BOTTOM: one row of up to three, 2 x 2 for four, three
    to a row for five or six."""
    columns = count if count <= 3 else 2 if count == 4 else 3
    rows = math.ceil(count / columns)
    width = (CONTENT_W - POINT_GAP * (columns - 1)) / columns
    height = (BOTTOM - top - POINT_GAP * (rows - 1)) / rows
    return [(LEFT + (i % columns) * (width + POINT_GAP), top + (i // columns) * (height + POINT_GAP), width, height)
            for i in range(count)]


def _point_text_room(card):
    """(width, height) of a card's supporting text: below the number and the title."""
    return card[2] - 0.5, card[3] - 1.05


def points_room(headline, count):
    """(width, height) of each point's supporting text on a page of `count` points under `headline`; the writer checks
    every point against it."""
    top = TOP + (_text_height(headline, CONTENT_W, HEADLINE_SIZE) + HEADLINE_GAP if headline else 0)
    return _point_text_room(_point_grid(max(1, min(count, MAX_POINTS)), top)[-1])


def _points(name, page, headline):
    """Elements of a numbered points page: the headline, then one card per point (number, title, supporting text)."""
    points = [p for p in page.get('points') or [] if (p.get('title') or '').strip()][:MAX_POINTS]
    elements, problems = [], []
    top = TOP
    if headline:
        height = _text_height(headline, CONTENT_W, HEADLINE_SIZE)
        elements.append(_box(f'{name} headline', 'text', (LEFT, TOP, CONTENT_W, height), text=headline, size=HEADLINE_SIZE,
                             bold=True, color='heading'))
        top = TOP + height + HEADLINE_GAP
    for index, (card, point) in enumerate(zip(_point_grid(len(points), top), points), start=1):
        width, height = _point_text_room(card)
        text = (point.get('text') or '').strip()
        size = _fit_size(text, width, height, POINT_TEXT_SIZES)
        if text and not fits(text, width, height, POINT_TEXT_SIZES[-1]):
            problems.append(f'{name} point {index}: potential text overflow at {size} pt — shorten the point')
        elements.append(_box(f'{name} point {index}', 'point', card, number=f'{index:02d}', title=point['title'].strip(),
                             body=text, size=size, text='\n'.join(p for p in (f'{index:02d}', point['title'].strip(), text) if p)))
    return elements, problems


def _snapshot(name, rows):
    """The company snapshot's caption and table beside the body, as many rows as fit."""
    rows = [[str(a), str(b)] for a, b in rows if str(a).strip() and str(b).strip()][:MAX_SNAPSHOT]
    widths = list(SNAPSHOT_WIDTHS)
    header = _row_height(['Company Snapshot', ''], widths)
    heights, used = [], header
    for row in rows:
        height = _row_height(row, widths)
        if TOP + 0.05 + used + height > BOTTOM:
            break
        heights.append(height)
        used += height
    rows = rows[:len(heights)]
    return [_box(f'{name} snapshot', 'table', (SNAPSHOT_X, TOP + 0.05, SNAPSHOT_W, used), columns=['Company Snapshot', ''],
                 rows=rows, widths=widths, heights=[header] + heights, snapshot=True)]


def _tiles(name, items, y):
    rows = 1 if len(items) <= 5 else 2
    per_row = math.ceil(len(items) / rows)
    height = 1.3 if rows == 1 else 1.1
    width = (CONTENT_W - 0.2 * (per_row - 1)) / per_row
    tiles = []
    for index, item in enumerate(items):
        row, column = divmod(index, per_row)
        text = '\n'.join(p for p in (item['value'], item['label'], item.get('note') or '') if p)
        tiles.append(_box(f'{name} tile {index + 1}', 'tile', (LEFT + column * (width + 0.2), y + row * (height + 0.2), width, height),
                          text=text, item=item))
    return tiles, y + rows * height + (rows - 1) * 0.2


def _page_slides(number, page, pictured):
    """[(elements, problems)] for one page: its main slide, then a slide per further table or chart."""
    name = f'page {number}'
    title = page.get('title', '')
    blocks = page.get('blocks') or []
    layout = _layout(page)
    problems = []
    if pictured and layout not in PICTURE_LAYOUTS:
        problems.append(f'image not placed: this page shows {"key figures" if layout == "kpis" else "a " + layout}; '
                        'put pictures on a text page or the cover')
    if layout == 'divider':
        return [([_box(f'{name} section name', 'text', (0.8, 2.9, 11.7, 1.3), text=title, size=40, heading=True, bold=True,
                       color='white')] + ([_box(f'{name} note', 'text', (0.8, 4.3, 11.7, 1.2), text=page['body'], size=16,
                                                color='white')] if (page.get('body') or '').strip() else []),
                 problems, 'divider')]
    if layout == 'qa':
        return [(elements, problems if i == 0 else [], 'content') for i, elements in enumerate(_qa_slides(name, page, title))]
    first = {kind: next((i for i, b in enumerate(blocks) if b['type'] == kind), None) for kind in ('kpis', 'table', 'chart')}
    used = set()
    if layout == 'kpis':
        used |= {first['kpis']} | ({first['chart']} if first['chart'] is not None else set())
    elif layout in ('table', 'chart'):
        used.add(first[layout])
    extra = [b for i, b in enumerate(blocks) if i not in used and b['type'] not in ('table', 'chart')]
    headline = (page.get('headline') or '').strip()
    lead = [headline] if layout != 'text' else []  # a text page draws its headline on its own; elsewhere it leads the text
    text = '\n\n'.join(p for p in lead + [page.get('body') or ''] + ['\n'.join(block_lines(b)) for b in extra] if p.strip())
    slides = []
    if layout == 'kpis':
        elements = _heading(name, page, title)
        tiles, below = _tiles(name, blocks[first['kpis']]['items'], TOP)
        elements += tiles
        below += 0.3
        if first['chart'] is not None:
            elements.append(_box(f'{name} chart', 'chart', (LEFT, below, 7.7 if text else CONTENT_W, BOTTOM - below),
                                 block=blocks[first['chart']]))
            if text:
                elements.append(_body(name, (8.6, below, 4.1, BOTTOM - below), text, (13, 12, 11)))
        elif text:
            elements.append(_body(name, (LEFT, below, CONTENT_W, BOTTOM - below), text))
        slides.append((elements, problems, 'content'))
    elif layout == 'table':
        slides += [(elements, problems if i == 0 else [], 'content')
                   for i, elements in enumerate(_table_slides(name, page, title, blocks[first['table']], text, True))]
    elif layout == 'chart':
        elements = _heading(name, page, title)
        width = 8.0 if text else CONTENT_W
        elements.append(_box(f'{name} chart', 'chart', (LEFT, TOP, width, BOTTOM - TOP), block=blocks[first['chart']]))
        if text:
            elements.append(_body(name, (9.0, TOP, 3.7, BOTTOM - TOP), text, (13, 12, 11)))
        slides.append((elements, problems, 'content'))
    elif page.get('points'):
        elements = _heading(name, page, title)
        cards, point_problems = _points(name, page, headline)
        if pictured:
            problems.append('image not placed: this page shows numbered points; put pictures on a text page or the cover')
        slides.append((elements + cards, problems + point_problems, 'content'))
    else:
        elements = _heading(name, page, title)
        snapshot = page.get('snapshot') or []
        if snapshot and pictured:
            problems.append('image not placed: this page shows the company snapshot; put pictures on a text page or the cover')
            pictured = False
        body_w, room = body_room(headline, pictured, bool(snapshot))
        top = BOTTOM - room
        if headline:
            elements.append(_box(f'{name} headline', 'text', (LEFT, TOP, body_w, top - HEADLINE_GAP - TOP), text=headline,
                                 size=HEADLINE_SIZE, bold=True, color='heading'))
        elements.append(_body(name, (LEFT, top, body_w, room), text))
        if snapshot:
            elements += _snapshot(name, snapshot)
        if pictured:
            elements.append({'name': f'{name} picture', 'role': 'picture', **PAGE_PICTURE})
        slides.append((elements, problems, 'content'))
    for index, block in enumerate(blocks):
        if index in used:
            continue
        if block['type'] == 'table':
            slides += [(elements, [], 'content') for elements in
                       _table_slides(f'{name} table {index + 1}', page, title, block, '', False)]
        elif block['type'] == 'chart':
            elements = _heading(f'{name} chart {index + 1}', page, f'{title} (continued)')
            elements.append(_box(f'{name} chart {index + 1}', 'chart', (LEFT, TOP, CONTENT_W, BOTTOM - TOP), block=block))
            slides.append((elements, [], 'content'))
    return slides


def _cover(deal, brand, pictured):
    text_w = COVER_PANEL_W - 1.4 if pictured else 11.7
    elements = []
    if brand.get('logo'):
        w, h = _fit_picture(brand['logoSize'], 2.8, 0.9)
        elements.append(_box('cover logo', 'logo', (0.8, 0.6, w + 0.36, h + 0.3), card=True, inner=(w, h)))
    name = deal.company_name
    size = 40 if len(name) <= 28 else 34 if len(name) <= 44 else 28
    if pictured:
        size = min(size, 34)
    # Beside a picture the column is narrow: the subtitle is smaller and may take two lines.
    title_h, subtitle_h, subtitle_size = (2.0, 0.8, 18) if pictured else (1.6, 0.6, 20)
    subtitle_y = 2.4 + title_h
    elements += [
        _box('cover title', 'text', (0.8, 2.3, text_w, title_h), text=name, size=size, heading=True, bold=True, color='white',
             caps=True),
        _box('cover subtitle', 'text', (0.8, subtitle_y, text_w, subtitle_h), text='Confidential Information Memorandum',
             size=subtitle_size, color='accent'),
        _box('cover presenter', 'text', (0.8, subtitle_y + subtitle_h + 0.1, text_w, 0.8),
             text=f'Presented by {deal.organization.name}\n{date.today():%B %Y}', size=14, color='white'),
    ]
    return {'kind': 'cover', 'page': None, 'picture': COVER_PICTURE if pictured else None, 'elements': elements}


def plan_pages(deal, pages, cover_image=False, page_images=(), brand=None):
    """Return the slide plan: one dict per slide ({kind, page, elements, ...}) with positioned elements (inches)."""
    brand = brand if brand is not None else {'notice': '', 'about': '', 'logo': None, 'name': deal.organization.name}
    sections = list(dict.fromkeys(p['section'] for p in pages if p.get('section')))
    sectioned = len(sections) >= 2
    plan = [_cover(deal, brand, cover_image)]
    if brand.get('notice'):
        rect = (LEFT, TOP, CONTENT_W, BOTTOM - TOP)
        plan.append({'kind': 'notice', 'page': None, 'elements': _heading('notice', None, 'Important Notice') +
                     [_body('notice', rect, brand['notice'], (12, 11, 10))]})
    contents = None
    if sectioned:
        contents = {'kind': 'contents', 'page': None, 'elements': _heading('contents', None, 'Contents'), 'entries': []}
        plan.append(contents)
    about = None
    if brand.get('about'):
        about = {'kind': 'about', 'page': None, 'elements': _heading('about', None, f"About {brand.get('name') or ''}".strip()) +
                 [_body('about', (LEFT, TOP, CONTENT_W, BOTTOM - TOP), brand['about'])]}
    current = None
    for number, page in enumerate(pages, start=1):
        section = page.get('section')
        if about and section == APPENDIX:
            plan.append(about)
            if contents is not None:
                contents['entries'].append((about['elements'][-2]['text'], len(plan)))
            about = None
        if sectioned and section and section != current:
            current = section
            index = sections.index(section) + 1
            plan.append({'kind': 'divider', 'page': None, 'section': section, 'elements': [
                _box(f'divider {index} number', 'text', (0.8, 2.3, 11.7, 0.7), text=f'{index:02d}', size=28, heading=True,
                     color='accent'),
                _box(f'divider {index} name', 'text', (0.8, 3.0, 11.7, 1.3), text=section, size=40, heading=True, bold=True,
                     color='white', caps=True)]})
            if contents is not None:
                contents['entries'].append((section, len(plan)))
        empty = not (page.get('body') or '').strip() and not page.get('blocks') and not page.get('points')
        for index, (elements, problems, kind) in enumerate(_page_slides(number, page, number in page_images)):
            plan.append({'kind': kind, 'page': number, 'elements': elements, 'problems': problems,
                         'empty': empty and index == 0})
    if about:
        plan.append(about)
        if contents is not None:
            contents['entries'].append((about['elements'][-2]['text'], len(plan)))
    if contents is not None:
        names = '\n'.join(f'{n:02d}    {label}' for n, (label, _) in enumerate(contents['entries'], start=1))
        numbers = '\n'.join(str(slide) for _, slide in contents['entries'])
        height = min(BOTTOM - TOP, len(contents['entries']) * 0.42 + 0.2)
        contents['elements'] += [_box('contents sections', 'text', (LEFT, TOP + 0.2, 9.4, height), text=names, size=18,
                                      color='text', spacing=1.5),
                                 _box('contents slides', 'text', (10.4, TOP + 0.2, 2.3, height), text=numbers, size=18,
                                      color='muted', align='right', spacing=1.5)]
    logo = bool(brand.get('logo'))
    notes = {number: str(page.get('sources_note') or '').strip() for number, page in enumerate(pages, start=1)}
    for index, slide in enumerate(plan):
        if slide['kind'] in ('cover', 'divider'):
            continue
        note = notes.get(slide.get('page')) or ''
        footer_w = 10.7 if logo else CONTENT_W
        if note:
            note_w = footer_w - 4.6
            note = note if fits(note, note_w, FOOTER_H, 9) else note[:_per_line(note_w, 9) - 1].rsplit(';', 1)[0] + ' …'
            slide['elements'].append(_box(f'slide {index + 1} sources', 'text', (LEFT + 4.6, FOOTER_Y, note_w, FOOTER_H),
                                          text=note, size=9, color='muted', align='right'))
            footer_w = 4.4
        slide['elements'].append(_box(f'slide {index + 1} footer', 'text', (LEFT, FOOTER_Y, footer_w, FOOTER_H),
                                      text=f'{deal.company_name} · Confidential · {index + 1}', size=10, color='muted'))
        if logo:
            w, h = _fit_picture(brand['logoSize'], FOOTER_LOGO[2], FOOTER_LOGO[3])
            slide['elements'].append(_box(f'slide {index + 1} logo', 'logo', (FOOTER_LOGO[0] + FOOTER_LOGO[2] - w, FOOTER_LOGO[1], w, h)))
    return plan


def layout_findings(plan):
    """[(page_number or None, message)] from the deterministic geometry and text-fit checks."""
    findings = []
    for slide in plan:
        page = slide.get('page')
        problems = validate_slide(slide, width=WIDTH, height=HEIGHT)
        findings += [(page, p) for p in problems]
        for element in slide['elements']:
            if element.get('size') and element.get('text') and element['role'] in ('text', 'qa'):
                flagged = any(p.startswith(f"{element['name']}: potential text overflow") for p in problems)
                spacing = element.get('spacing', 1.2)
                if not flagged and _text_height(element['text'], element['w'], element['size'], spacing) > element['h'] + 0.05:
                    findings.append((page, f"{element['name']}: potential text overflow at {element['size']} pt — shorten "
                                           'the text or split the page'))
        if slide.get('empty'):
            findings.append((page, 'page has no content'))
        findings += [(page, p) for p in slide.get('problems') or []]
    return findings


def slide_map(plan):
    """{page number: index of its first slide} (slide 0 is the cover)."""
    first = {}
    for index, spec in enumerate(plan):
        if spec.get('page') and spec['page'] not in first:
            first[spec['page']] = index
    return first


# ---- drawing -------------------------------------------------------------------------------------

def _colour(theme, name):
    return WHITE if name == 'white' else theme.get(name, name)


def _see_through(shape, percent):
    """Make a shape's solid fill `percent` opaque (an a:alpha on its colour)."""
    from pptx.oxml.ns import qn
    from lxml import etree

    colour = shape.fill._xPr.find(qn('a:solidFill')).find(qn('a:srgbClr'))
    etree.SubElement(colour, qn('a:alpha')).set('val', str(int(percent * 1000)))


def _rect(slide, x, y, w, h, fill, shape=MSO_SHAPE.RECTANGLE):
    box = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    box.fill.solid()
    box.fill.fore_color.rgb = _rgb(fill)
    box.line.fill.background()
    return box


def _run(paragraph, text, size, colour, font, bold=False, caps=False):
    run = paragraph.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = _rgb(colour)
    run.font.name = font
    if caps:
        run.font._rPr.set('cap', 'small')
    return run


def _textbox(slide, element, theme):
    box = slide.shapes.add_textbox(Inches(element['x']), Inches(element['y']), Inches(element['w']), Inches(element['h']))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    font = theme['headingFont'] if element.get('heading') else theme['font']
    for index, line in enumerate(str(element['text']).split('\n')):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        if element.get('align') == 'right':
            paragraph.alignment = PP_ALIGN.RIGHT
        elif element.get('justify') and not LONG_WORD.search(line):  # a web address would stretch a justified line
            paragraph.alignment = PP_ALIGN.JUSTIFY
        if element.get('spacing'):
            paragraph.line_spacing = element['spacing']
        _run(paragraph, line, element['size'], _colour(theme, element.get('color', 'text')), font, element.get('bold', False),
             element.get('caps', False))
    return box


def _qa(slide, element, theme):
    box = slide.shapes.add_textbox(Inches(element['x']), Inches(element['y']), Inches(element['w']), Inches(element['h']))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    first = True
    for entry in element['entries']:
        parts = [(entry[1], 11, 'text', False)] if entry[0] == 'intro' else [(entry[1], 12, 'heading', True),
                                                                              (entry[2], 11, 'text', False)]
        for index, (text, size, colour, bold) in enumerate(parts):
            paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
            first = False
            if index == len(parts) - 1:
                paragraph.space_after = Pt(8)
            _run(paragraph, text, size, theme[colour], theme['font'], bold)


def _tile(slide, element, theme):
    item = element['item']
    tile = _rect(slide, element['x'], element['y'], element['w'], element['h'], theme['panel'], MSO_SHAPE.ROUNDED_RECTANGLE)
    tile.adjustments[0] = 0.08
    _rect(slide, element['x'], element['y'] + 0.18, 0.06, element['h'] - 0.36, theme['accent'])
    frame = tile.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left, frame.margin_right = Inches(0.25), Inches(0.12)
    value_size = max(16, min(30, int((element['w'] - 0.4) * 72 / (0.56 * max(len(item['value']), 1)))))
    lines = [(item['value'], value_size, theme['heading'], True, theme['headingFont']),
             (item['label'], 12, theme['text'], True, theme['font'])]
    if item.get('note'):
        lines.append((item['note'], 10, theme['muted'], False, theme['font']))
    for index, (text, size, colour, bold, font) in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.LEFT
        _run(paragraph, text, size, colour, font, bold)


def _point(slide, element, theme):
    """A numbered point card: a panel with an accent rule on top, the number, the title and the supporting text."""
    x, y, w, h = element['x'], element['y'], element['w'], element['h']
    _rect(slide, x, y, w, h, theme['panel'])
    _rect(slide, x, y, w, 0.05, theme['accent'])
    box = slide.shapes.add_textbox(Inches(x + 0.25), Inches(y + 0.18), Inches(w - 0.5), Inches(h - 0.3))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    _run(frame.paragraphs[0], element['number'], 22, theme['accent'], theme['headingFont'], True)
    title = frame.add_paragraph()
    title.space_before = Pt(2)
    _run(title, element['title'], 15, theme['heading'], theme['headingFont'], True)
    if element.get('body'):
        body = frame.add_paragraph()
        body.space_before = Pt(6)
        body.alignment = PP_ALIGN.JUSTIFY
        _run(body, element['body'], element['size'], theme['text'], theme['font'])


def _cell(cell, text, theme, fill, colour, bold=False, right=False):
    cell.fill.solid()
    cell.fill.fore_color.rgb = _rgb(fill)
    cell.margin_left = cell.margin_right = Inches(0.08)
    cell.margin_top = cell.margin_bottom = Inches(0.04)
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame = cell.text_frame
    frame.word_wrap = True
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.RIGHT if right else PP_ALIGN.LEFT
    _run(paragraph, text, 11, colour, theme['font'], bold)
    _rules(cell, theme['grid'])


def _rules(cell, colour):
    """Investment-bank table lines: a hairline under each row, no vertical lines."""
    from lxml import etree
    from pptx.oxml.ns import qn

    properties = cell._tc.get_or_add_tcPr()
    for side in ('a:lnL', 'a:lnR', 'a:lnT', 'a:lnB'):
        for old in properties.findall(qn(side)):
            properties.remove(old)
    for side, show in (('a:lnL', False), ('a:lnR', False), ('a:lnT', False), ('a:lnB', True)):
        line = etree.SubElement(properties, qn(side), w=str(9525 if show else 0))
        if show:
            etree.SubElement(etree.SubElement(line, qn('a:solidFill')), qn('a:srgbClr'), val=colour)
        else:
            etree.SubElement(line, qn('a:noFill'))
    # the line properties must come before the cell fill in a:tcPr
    for fill in [c for c in properties if c.tag in (qn('a:solidFill'), qn('a:noFill'))]:
        properties.remove(fill)
        properties.append(fill)


def _table(slide, element, theme):
    columns, rows = element['columns'], element['rows']
    frame = slide.shapes.add_table(len(rows) + 1, len(columns), Inches(element['x']), Inches(element['y']),
                                   Inches(element['w']), Inches(element['h']))
    table = frame.table
    table.first_row, table.horz_banding = True, False
    for index, width in enumerate(element['widths']):
        table.columns[index].width = Inches(width)
    for index, height in enumerate(element['heights']):
        table.rows[index].height = Inches(height)
    numeric = [c > 0 and rows and sum(bool(NUMBER_CELL.match(r[c].strip())) for r in rows if r[c].strip()) * 2
               >= max(1, sum(1 for r in rows if r[c].strip())) for c in range(len(columns))]
    if element.get('snapshot'):
        table.cell(0, 0).merge(table.cell(0, len(columns) - 1))
    for c, name in enumerate(columns):
        if element.get('snapshot') and c:
            continue
        _cell(table.cell(0, c), name, theme, theme['headerFill'], theme['headerText'], bold=True, right=numeric[c])
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            label = element.get('snapshot') and c == 0
            _cell(table.cell(r, c), value, theme, theme['background'] if r % 2 else theme['band'],
                  theme['muted'] if label else theme['text'], bold=bool(label),
                  right=not element.get('snapshot') and numeric[c] and bool(NUMBER_CELL.match(value.strip())))


def _number_format(block):
    values = [abs(v) for s in block['series'] for v in s['values'] if v is not None]
    top = max(values, default=0)
    if block.get('format') == 'percent':
        return '0.0"%"'
    symbol = CURRENCY_SYMBOLS.get(block.get('currency') or 'USD', '') if block.get('format') == 'money' else ''
    prefix = f'"{symbol}"' if symbol else ''
    if top >= 1_000_000:
        return f'{prefix}#,##0.0,,"M"'
    if top >= 10_000 and symbol:
        return f'{prefix}#,##0,"K"'
    whole = all(float(v) == int(v) for v in values)
    return f'{prefix}#,##0' if whole else f'{prefix}#,##0.0#'


def _series_colours(theme, count):
    """Bar and line colours: one or two series in the brand's colours (accent, then a neutral that reads on the
    background), more in the validated categorical palette."""
    if count > 3:
        return SERIES
    if theme.get('dark'):
        return (theme['accent'], 'A9B1BD', '6F7C8F') + SERIES[3:]
    return (theme['primary'], theme['accent'], '8C96A8') + SERIES[3:]


def _pie(categories, values):
    """(categories, values) of the positive slices, the smallest beyond MAX_SLICES folded into Other; None if none."""
    slices = sorted([(c, v) for c, v in zip(categories, values) if v is not None and v > 0], key=lambda s: -s[1])
    if not slices:
        return None
    if len(slices) > MAX_SLICES:
        slices = slices[:MAX_SLICES - 1] + [('Other', sum(v for _, v in slices[MAX_SLICES - 1:]))]
    return [c for c, _ in slices], [v for _, v in slices]


def _chart(slide, element, theme):
    block = element['block']
    kind, categories, series = block['chartType'], block['categories'], block['series']
    pie = _pie(categories, series[0]['values']) if kind == 'pie' else None
    if kind == 'pie' and pie is None:
        kind = 'bar'
    data = CategoryChartData(number_format=_number_format(block))
    if kind == 'pie':
        data.categories = pie[0]
        data.add_series(series[0]['name'], pie[1])
        chart_type = XL_CHART_TYPE.PIE
    else:
        data.categories = categories
        for entry in series:
            data.add_series(entry['name'], entry['values'])
        chart_type = XL_CHART_TYPE.COLUMN_CLUSTERED if kind == 'bar' else XL_CHART_TYPE.LINE_MARKERS
    frame = slide.shapes.add_chart(chart_type, Inches(element['x']), Inches(element['y']), Inches(element['w']),
                                   Inches(element['h']), data)
    chart = frame.chart
    chart.font.size = Pt(11)
    chart.font.name = theme['font']
    chart.font.color.rgb = _rgb(theme['muted'])
    chart.has_title = bool(block.get('title'))
    if chart.has_title:
        chart.chart_title.text_frame.text = block['title']
        for paragraph in chart.chart_title.text_frame.paragraphs:
            for run in paragraph.runs:
                run.font.size, run.font.bold = Pt(13), True
                run.font.color.rgb = _rgb(theme['text'])
    chart.has_legend = kind == 'pie' or len(series) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.RIGHT if kind == 'pie' else XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
        chart.legend.font.size = Pt(11)
    plot = chart.plots[0]
    if kind == 'pie':
        for index, point in enumerate(plot.series[0].points):
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = _rgb(SERIES[index % len(SERIES)])
            point.format.line.color.rgb = _rgb(theme['background'])
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.number_format, labels.number_format_is_linked = '0%', False
        labels.show_percentage, labels.show_value = True, False
        labels.position = XL_LABEL_POSITION.OUTSIDE_END
        labels.font.size = Pt(11)
        return
    value_axis = chart.value_axis
    value_axis.has_major_gridlines = True
    value_axis.major_gridlines.format.line.color.rgb = _rgb(theme['grid'])
    value_axis.major_gridlines.format.line.width = Pt(0.75)
    value_axis.format.line.fill.background()
    value_axis.major_tick_mark = XL_TICK_MARK.NONE
    value_axis.tick_labels.number_format = _number_format(block)
    value_axis.tick_labels.number_format_is_linked = False
    value_axis.tick_labels.font.size = Pt(10)
    category_axis = chart.category_axis
    category_axis.format.line.color.rgb = _rgb(theme['grid'] if theme.get('dark') else AXIS)
    category_axis.major_tick_mark = XL_TICK_MARK.NONE
    category_axis.tick_labels.font.size = Pt(11)
    if kind == 'bar':
        plot.gap_width = 80
        plot.overlap = -8 if len(series) > 1 else 0
    for index, entry in enumerate(plot.series):
        colour = _rgb(_series_colours(theme, len(series))[index % len(SERIES)])
        if kind == 'bar':
            entry.format.fill.solid()
            entry.format.fill.fore_color.rgb = colour
            entry.invert_if_negative = False
        else:
            entry.format.line.color.rgb = colour
            entry.format.line.width = Pt(2.25)
            entry.smooth = False
            if len(categories) <= MAX_MARKERS:
                entry.marker.style, entry.marker.size = XL_MARKER_STYLE.CIRCLE, 7
                entry.marker.format.fill.solid()
                entry.marker.format.fill.fore_color.rgb = colour
                entry.marker.format.line.color.rgb = _rgb(theme['background'])
            else:
                entry.marker.style = XL_MARKER_STYLE.NONE


def _picture(slide, data, box):
    slide.shapes.add_picture(io.BytesIO(data), Inches(box['x']), Inches(box['y']), Inches(box['w']), Inches(box['h']))


def _logo(slide, element, brand):
    if element.get('card'):
        card = _rect(slide, element['x'], element['y'], element['w'], element['h'], WHITE, MSO_SHAPE.ROUNDED_RECTANGLE)
        card.adjustments[0] = 0.1
        w, h = element['inner']
        _picture(slide, brand['logo'], {'x': element['x'] + (element['w'] - w) / 2, 'y': element['y'] + (element['h'] - h) / 2,
                                        'w': w, 'h': h})
    else:
        _picture(slide, brand['logo'], element)


def build_pptx(deal, pages, images=None, theme=None, brand=None):
    """Return (pptx bytes, slide plan). `images` = {'cover': jpeg bytes | None, 'pages': {n: jpeg bytes}},
    already cropped to the slot's shape (collateral.images.prepare); `brand` from brand_for()."""
    images = images or {'cover': None, 'pages': {}}
    theme = theme or theme_for(deal.organization)
    if 'dark' not in theme:
        theme = finish_theme({**DEFAULT_THEME, **theme})
    brand = brand if brand is not None else brand_for(deal.organization)
    plan = plan_pages(deal, pages, cover_image=bool(images.get('cover')), page_images=set(images.get('pages') or {}),
                      brand=brand)
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Inches(WIDTH), Inches(HEIGHT)
    blank = presentation.slide_layouts[6]
    for spec in plan:
        slide = presentation.slides.add_slide(blank)
        background = slide.background.fill
        background.solid()
        if spec['kind'] in ('cover', 'divider'):
            background.fore_color.rgb = _rgb(theme['primary'])
            if spec.get('picture'):
                _picture(slide, images['cover'], spec['picture'])
                _see_through(_rect(slide, 0, 0, COVER_PANEL_W, HEIGHT, theme['primary']), COVER_PANEL_ALPHA)
                _rect(slide, COVER_PANEL_W, 0, 0.06, HEIGHT, theme['accent'])
            elif spec['kind'] == 'cover':
                _rect(slide, 0.8, 1.95, 1.2, 0.05, theme['accent'])
            if spec['kind'] == 'divider':
                _rect(slide, 0.8, 4.4, 1.2, 0.05, theme['accent'])
        else:
            background.fore_color.rgb = _rgb(theme['background'])
            title = next((e for e in spec['elements'] if e['name'].endswith(' title') and e['role'] == 'text'), None)
            if title:
                _rect(slide, LEFT, title['y'] + title['h'] + 0.02, 0.9, 0.045, theme['accent'])
        for element in spec['elements']:
            role = element['role']
            if role == 'text':
                _textbox(slide, element, theme)
            elif role == 'qa':
                _qa(slide, element, theme)
            elif role == 'tile':
                _tile(slide, element, theme)
            elif role == 'point':
                _point(slide, element, theme)
            elif role == 'table':
                _table(slide, element, theme)
            elif role == 'chart':
                _chart(slide, element, theme)
            elif role == 'picture':
                _picture(slide, images['pages'][spec['page']], element)
            elif role == 'logo':
                _logo(slide, element, brand)
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue(), plan
