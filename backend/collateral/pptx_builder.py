"""The editable 16:9 PowerPoint of a CIM: the brand's theme, the seller's answers in the appendix, and the file itself.

The slides come from collateral.deck.plan_deck (renderer j1, D90): collateral.planner chooses a design for what each page
says, collateral.compositions lays it out, and collateral.drawing draws it with native text boxes, tables, charts and
shapes, so a broker can edit every one of them in PowerPoint. This module keeps the brand (colours, font, logo, notice, About
text, contacts), the running columns of the appendix, and build_pptx, which puts the planned elements on slides.

Layout is decided by code; the AI only writes text. Brokers do not pick a theme: the SOW excludes broker-selectable OM
themes. Text is set in the brand's font (Calibri, or Arial); the server renders them with the metric-compatible Carlito
and Liberation Sans fonts, so line breaks match PowerPoint's.
"""
import io
import re

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from . import measure
from .blocks import CURRENCY_SYMBOLS, block_lines
from .facts import without_label

WIDTH, HEIGHT = 13.333, 7.5
# Bump when the slides a given input produces change, so saving unchanged pages builds a new version.
RENDERER_VERSION = 'j1'
TEMPLATE_KEY = 'brand-16x9'
DEFAULT_THEME = {'primary': '142B4C', 'accent': 'C8A24A', 'text': '1D2433', 'muted': '6B7385', 'background': 'FFFFFF',
                 'heading': '', 'font': 'Calibri', 'headingFont': 'Calibri'}
FONTS = ('Calibri', 'Arial')  # brand fonts with metric-compatible server fonts (Carlito, Liberation Sans)
THEME_COLOURS = ('primary', 'accent', 'text', 'muted', 'background', 'heading')
HEX = re.compile(r'^#?([0-9A-Fa-f]{6})$')
WHITE, LIGHT, GRID, AXIS = 'FFFFFF', 'F3F5F8', 'E7E7E7', 'C2C2C2'

# Geometry (inches). Content sits between TOP and BOTTOM; the footer below.
LEFT, CONTENT_W = 0.55, 12.233
TOP, BOTTOM = 1.55, 6.75
COVER_STYLES = ('photo', 'solid')
PICTURE_LAYOUTS = ('text', 'text-image', 'notice', 'contents')
# The most reasons or initiatives a page takes.
MAX_POINTS = 6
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
    # A light tint of the accent for figure panels and key-insight boxes, and the accent as text where it reads.
    theme['tint'] = theme['panel'] if dark else _mix(background, theme['primary'], 0.055)
    if contrast(theme['accent'], background) >= 4.5:
        theme['accentText'] = theme['accent']
    elif not dark and contrast(_mix(theme['accent'], '000000', 0.35), background) >= 4.5:
        theme['accentText'] = _mix(theme['accent'], '000000', 0.35)
    else:
        theme['accentText'] = theme['heading']
    theme['divider'] = theme['panel'] if dark else _mix(background, theme['primary'], 0.06)
    return theme


def theme_for(organization):
    """The brand's CIM look: the owner console's theme (writing_rules['cimTheme']), over the older
    listing_rules['cim_theme'], over the defaults, then the derived colours (finish_theme). Only valid #RRGGBB colours
    are taken. `background` is the colour of every slide; `heading` the titles' colour."""
    from .branding import logo_bytes, palette_from_logo

    theme, chosen = dict(DEFAULT_THEME), False
    rules = organization.writing_rules or {}
    for source in ((organization.listing_rules or {}).get('cim_theme'), rules.get('cimTheme')):
        if isinstance(source, str):  # the owner console stores the theme as JSON text
            import json
            try:
                source = json.loads(source or '{}')
            except ValueError:
                source = {}
        chosen = chosen or any(HEX.match(str(source.get(k) or '')) for k in ('primary', 'accent')) if isinstance(source, dict) else chosen
        for key in THEME_COLOURS:
            match = HEX.match(str((source or {}).get(key) or '') if isinstance(source, dict) else '')
            if match:
                theme[key] = match.group(1).upper()
    logo = None if chosen else logo_bytes(organization)
    if logo:  # a brand with a logo but no colours takes them from the logo, never another brokerage's
        theme.update(palette_from_logo(logo))
    if rules.get('cimFont') in FONTS:
        theme['font'] = theme['headingFont'] = rules['cimFont']
    theme['coverStyle'] = rules.get('cimCoverStyle') if rules.get('cimCoverStyle') in COVER_STYLES else 'photo'
    return finish_theme(theme)


def brand_for(organization):
    """The brand's own CIM content from the owner console, checked for other brokerages' names (collateral.branding)."""
    from .branding import brand_content

    return brand_content(organization)


def brand_problems(brand):
    """[(severity, message)] of the brand's CIM content."""
    return list(brand.get('findings') or [])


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


# ---- text measures (real font widths, collateral.measure) ----------------------------------------------------


def _line_count(text, width, size, bold=False):
    return measure.line_count(text, max(width - 0.2, 0.2), size, bold)


def _text_height(text, width, size, spacing=1.0):
    return _line_count(text, width, size) * size * measure.LEADING * spacing / 72 + 0.1


def _box(name, role, rect, **extra):
    x, y, w, h = rect
    return {'name': name, 'role': role, 'x': round(x, 3), 'y': round(y, 3), 'w': round(w, 3), 'h': round(h, 3), **extra}


# ---- slide plans ---------------------------------------------------------------------------------

def _layout(page):
    """The page's drawing layout: its own when its blocks allow it, otherwise inferred from the blocks."""
    layout = page.get('layout') or ''
    types = [b['type'] for b in page.get('blocks') or []]
    if layout == 'divider':
        return 'divider'
    if layout == 'qa' or 'qa' in types:
        return 'qa'
    if layout in ('charts', 'bridge') and 'chart' in types:
        return layout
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
    lines = max(_line_count(cell, w + 0.02, size) for cell, w in zip(cells, widths))
    return max(0.3, 0.12 + lines * size * measure.LEADING / 72)


def _table_slides(name, block):
    """The slides' elements for one wide or long table of the appendix, its header row again on each."""
    columns, rows = block['columns'], block['rows']
    size = 11
    widths = _column_widths(columns, rows, least=CONTENT_W if len(columns) <= 6 else 8.5)
    table_w = sum(widths)
    header, heights = _row_height(columns, widths, size), [_row_height(row, widths, size) for row in rows]
    caption = block.get('title') or ''
    slides, start = [], 0
    while True:
        elements, y = [], QA_TOP
        if caption:
            elements.append(_box(f'{name} table title', 'text', (LEFT, y, table_w, 0.36),
                                 text=caption if not slides else f'{caption} (continued)', size=12, bold=True, color='text'))
            y += 0.4
        used, end = header, start
        while end < len(rows) and (end == start or used + heights[end] <= BOTTOM - y):
            used += heights[end]
            end += 1
        elements.append(_box(f'{name} table {len(slides) + 1}', 'table', (LEFT, y, table_w, used), columns=columns, rows=rows[start:end],
                             widths=widths, heights=[header] + heights[start:end], size=size))
        slides.append(elements)
        if end >= len(rows):
            return slides
        start = end


# The appendix: the seller's answers run on in two columns, each interview section starting where the one
# before it ends, so a long interview takes a few full slides instead of one half-empty slide per section.
QA_COLUMN_GAP = 0.45
QA_COLUMN_W = (CONTENT_W - QA_COLUMN_GAP) / 2
QA_SIZES = (11.5, 11)  # question, answer: readable before compact (D91)
QA_SECTION_SIZE, QA_SPACE = 13, 0.17
QA_WHOLE = 0.7  # an answer this short is never split over two columns
QA_TOP = 1.12  # under a one-line title
APPENDIX_TITLES = re.compile(r'^Seller Interview\s*[—–-]\s*', re.I)


def _qa_entries(pages):
    """[(page number, entry)] of the appendix pages in order: a heading per interview section, its question and answer
    pairs, and its table answers. An entry is ('section', text), ('intro', text), ('pair', question, answer) or
    ('table', block)."""
    entries = []
    for number, page in pages:
        section = re.sub(r'\s*\(continued\)$', '', APPENDIX_TITLES.sub('', page.get('title') or '')).strip()
        entries.append((number, ('section', section or 'Interview')))
        intro = '\n\n'.join(p.strip() for p in (page.get('headline') or '', page.get('body') or '') if p.strip())
        if intro:
            entries.append((number, ('intro', intro)))
        for block in page.get('blocks') or []:
            if block['type'] == 'qa':  # the importer's tag ("DEMO DATA |") is no part of the seller's answer
                entries += [(number, ('pair', i['question'], without_label(i['answer']))) for i in block['items']]
            elif block['type'] == 'table':
                entries.append((number, ('table', block)))
            else:
                lines = '\n'.join(block_lines(block))
                if lines:
                    entries.append((number, ('intro', lines)))
    return entries


def _qa_entry_height(entry):
    question, answer = QA_SIZES
    if entry[0] == 'section':
        return _text_height(entry[1], QA_COLUMN_W, QA_SECTION_SIZE) + QA_SPACE
    if entry[0] == 'intro':
        return _text_height(entry[1], QA_COLUMN_W, answer) + QA_SPACE
    return (_line_count(entry[1], QA_COLUMN_W, question) * question + _line_count(entry[2], QA_COLUMN_W, answer) * answer) \
        * measure.LEADING / 72 + QA_SPACE


def _qa_columns(queue, column_h, first=None):
    """The entries set in columns `column_h` inches high (the first column `first` high when given): [('text', [(page, entry, height)])
    or ('slide', page, table)]."""
    columns, current, used = [], [], 0.0

    def limit():
        return first if first is not None and not columns else column_h

    def close():
        nonlocal current, used
        if current:
            columns.append(('text', current))
        current, used = [], 0.0

    for index, (number, entry) in enumerate(queue):
        if entry[0] == 'table':
            block = entry[1]
            widths = _column_widths(block['columns'], block['rows'], QA_COLUMN_W, QA_COLUMN_W)
            heights = [_row_height(block['columns'], widths, 9.5)] + [_row_height(row, widths, 9.5) for row in block['rows']]
            height = (0.3 if block.get('title') else 0) + sum(heights) + QA_SPACE + 0.05
            if len(block['columns']) <= 4 and height <= limit():
                if used + height > limit():
                    close()
                current.append((number, ('table', block, widths, heights), height))
                used += height
            else:  # a wide or long table gets slides of its own
                close()
                columns.append(('slide', number, block))
            continue
        height = _qa_entry_height(entry)
        if entry[0] == 'section':
            follows = next((e for _n, e in queue[index + 1:index + 2] if e[0] != 'table'), None)
            least = height + (min(_qa_entry_height(follows), 0.7) if follows else 0)
            if used + least > limit():  # a section heading never ends a column
                close()
        elif entry[0] == 'pair' and used + height > limit() and height <= QA_WHOLE:
            close()  # a short answer stays whole
        elif entry[0] == 'pair' and used + height > limit():
            question, answer = entry[1], entry[2].split(' ')
            continued = False
            while answer:
                head = question + (' (continued)' if continued else '')
                low, high = 1, len(answer)  # the most words that fit what is left of the column
                while low < high:
                    middle = (low + high + 1) // 2
                    if used + _qa_entry_height(('pair', head, ' '.join(answer[:middle]))) <= limit():
                        low = middle
                    else:
                        high = middle - 1
                take = low
                if 0 < len(answer) - take < 12:  # never a few words alone at the top of the next column
                    take = max(1, len(answer) - 12)
                part = ('pair', head, ' '.join(answer[:take]))
                if current and (take < min(12, len(answer)) or used + _qa_entry_height(part) > limit()):
                    # too little room for a useful part: next column
                    close()
                    continue
                size = _qa_entry_height(part)
                current.append((number, part, size))
                used += size
                answer, continued = answer[take:], True
                if answer:
                    close()
            continue
        elif used + height > limit():
            close()
        current.append((number, entry, height))
        used += height
    close()
    return columns


def _even_room(queue):
    """The lowest column height that needs no more slides than full columns do, so the columns of the whole appendix end level and the
    last slide is as full as the others."""
    full = BOTTOM - QA_TOP
    columns = _qa_columns(queue, full)
    if any(c[0] == 'slide' for c in columns):
        return full
    slides, best = (len(columns) + 1) // 2, full
    room = full - 0.1
    while room > 1.4 and (len(_qa_columns(queue, room)) + 1) // 2 <= slides:
        best, room = room, room - 0.1
    return best


def _joined(parts):
    """The entries of a slide's columns with each answer that ran over a column put back in one piece."""
    out = []
    for number, entry, _height in parts:
        if out and entry[0] == 'pair' and out[-1][1][0] == 'pair' and entry[1] == f'{out[-1][1][1]} (continued)':
            out[-1] = (out[-1][0], ('pair', out[-1][1][1], f'{out[-1][1][2]} {entry[2]}'))
        else:
            out.append((number, entry))
    return out


def _level(columns, room):
    """Two columns of text set again so they end as level as the answers allow: the left one is given the height that leaves the
    right one ending closest to it."""
    if any(kind != 'text' or any(e[0] == 'table' for _n, e, _h in parts) for kind, parts in columns):
        return columns  # a table in a column keeps its place
    queue = _joined([part for _kind, parts in columns for part in parts])
    best, first = None, max(1.0, sum(h for _k, parts in columns for _n, _e, h in parts) / 2 - 0.6)
    while first <= room + 0.001:
        found = _qa_columns(queue, room, first)
        if len(found) <= 2:
            ends = [sum(h for _n, _e, h in parts) for _k, parts in found]
            gap = abs(ends[0] - ends[-1]) if len(found) == 2 else ends[0]
            if best is None or gap < best[0] - 0.001:
                best = (gap, found)
        first += 0.05
    return best[1] if best else columns


def _qa_flow(pages):
    """The appendix slides for consecutive question-and-answer pages: [{'elements', 'page', 'pages'}] where `pages` are the
    numbers of the pages that start on the slide."""
    queue = _qa_entries(pages)
    columns = _qa_columns(queue, _even_room(queue))
    slides, seen, current = [], set(), ['']

    def add(elements, numbers, entries=()):
        fresh = [n for n in dict.fromkeys(numbers) if n not in seen]
        seen.update(fresh)
        sections = [] if entries and entries[0][0] == 'section' else [current[0]]  # the section a slide opens in, then those it starts
        for entry in entries:
            if entry[0] == 'section':
                sections.append(entry[1])
                current[0] = entry[1]
        slides.append({'elements': elements, 'page': (fresh or list(numbers))[0], 'pages': fresh, 'sections': [s for s in dict.fromkeys(sections) if s]})

    queue_columns = list(columns)
    while queue_columns:
        column = queue_columns.pop(0)
        part = f'appendix part {len(slides) + 1}'
        if column[0] == 'slide':
            for elements in _table_slides(part, column[2]):
                add(elements, [column[1]], [('section', current[0])])
            continue
        pair = [column] + ([queue_columns.pop(0)] if queue_columns and queue_columns[0][0] == 'text' else [])
        pair = _level(pair, BOTTOM - QA_TOP)
        elements, numbers = [], []
        for side, (_kind, entries) in enumerate(pair):
            x, y, run = LEFT + side * (QA_COLUMN_W + QA_COLUMN_GAP), QA_TOP, []
            numbers += [n for n, _e, _h in entries]

            def text_box(run, y):
                height = sum(h for _e, h in run)
                body = '\n'.join('\n'.join(e[1:]) for e, _h in run)
                elements.append(_box(f'{part} answers {side + 1}.{len(elements)}', 'qa', (x, y, QA_COLUMN_W, height), text=body,
                                     entries=[e for e, _h in run], size=QA_SIZES[1], sizes=QA_SIZES))
                return y + height

            for _n, entry, height in entries:
                if entry[0] != 'table':
                    run.append((entry, height))
                    continue
                if run:
                    y, run = text_box(run, y), []
                _t, block, widths, heights = entry
                if block.get('title'):
                    elements.append(_box(f'{part} table title {side + 1}.{len(elements)}', 'text', (x, y, QA_COLUMN_W, 0.28),
                                         text=block['title'], size=10, bold=True, color='heading'))
                    y += 0.3
                elements.append(_box(f'{part} table {side + 1}.{len(elements)}', 'table', (x, y, QA_COLUMN_W, sum(heights)),
                                     columns=block['columns'], rows=block['rows'], widths=widths, heights=heights, size=9.5))
                y += sum(heights) + QA_SPACE + 0.05
            if run:
                text_box(run, y)
        add(elements, numbers, [e for _k, parts in pair for _n, e, _h in parts])
    return slides


# ---- composed pages (renderer c1, D85) ---------------------------------------------------------------
# A page with a template is drawn from its modules (collateral.modules) like the reference OMs: the title with a lede
# under it, then cards, figure tiles, steps, a table, a sidebar or a photo, and a takeaway bar at the foot.


def _contact_rows(deal, brand):
    """The contact table's rows: the deal's broker, then the brand's own contact details."""
    contact, broker = brand.get('contact') or {}, getattr(deal, 'broker', None)
    rows = []
    name = contact.get('name') or getattr(broker, 'full_name', '')
    if name:
        rows.append(['Contact', name + (f", {contact['title']}" if contact.get('title') else '')])
    for label, value in (('Email', contact.get('email') or getattr(broker, 'email', '')),
                         ('Phone', contact.get('phone') or getattr(broker, 'phone', '')), ('Website', contact.get('website')),
                         ('Address', contact.get('address')), ('Reference', getattr(deal, 'code_name', '') or getattr(deal, 'code', ''))):
        if value:
            rows.append([label, str(value)])
    return rows


def layout_findings(plan):
    """[(page_number or None, message)] of what the plan itself shows to be wrong: text or rows that do not fit, texts over each
    other, soft pictures, pages without content."""
    from .deck import findings

    return [(slide.get('page'), p) for slide in plan for p in findings(slide) + (['page has no content'] if slide.get('empty') else [])]


def slide_map(plan):
    """{page number: index of its first slide} (slide 0 is the cover)."""
    first = {}
    for index, spec in enumerate(plan):
        for page in spec.get('pages') or ([spec['page']] if spec.get('page') else []):
            first.setdefault(page, index)
    return first


# ---- drawing -------------------------------------------------------------------------------------

def _colour(theme, name):
    return WHITE if name == 'white' else theme.get(name, name)


def _flat(shape):
    """A shape without the theme's effects: no drop shadow, as in the reference OMs."""
    style = shape._element.find('{http://schemas.openxmlformats.org/presentationml/2006/main}style')
    if style is not None:
        shape._element.remove(style)
    return shape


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
    frame.margin_left = frame.margin_right = 0  # text starts on the same edge as the rules, tables and panels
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
    question_size, answer_size = element.get('sizes') or (12, 11)
    frame = _frame(slide, element['x'], element['y'], element['w'], element['h'], (0.0, 0.05, 0.02, 0.02))
    first = True
    for entry in element['entries']:
        if entry[0] == 'section':
            parts = [(entry[1], QA_SECTION_SIZE, 'accentText', True)]
        elif entry[0] == 'intro':
            parts = [(entry[1], answer_size, 'text', False)]
        else:
            parts = [(entry[1], question_size, 'heading', True), (entry[2], answer_size, 'text', False)]
        for index, (text, size, colour, bold) in enumerate(parts):
            paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
            first = False
            if index == len(parts) - 1:
                paragraph.space_after = Pt(round(QA_SPACE * 72))  # the space the layout counted, so the columns end where it planned
            _run(paragraph, text, size, theme[colour], theme['font'], bold)


def _cell(cell, text, theme, fill, colour, bold=False, right=False, size=11, header=False):
    cell.fill.solid()
    cell.fill.fore_color.rgb = _rgb(fill)
    cell.margin_left = cell.margin_right = Inches(0.08)
    cell.margin_top = cell.margin_bottom = Inches(0.04)
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame = cell.text_frame
    frame.word_wrap = True
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.RIGHT if right else PP_ALIGN.LEFT
    _run(paragraph, text, size, colour, theme['font'], bold)
    _rules(cell, theme['heading'] if header else theme['grid'], 19050 if header else 9525)


def _rules(cell, colour, weight=9525, top=None):
    """Investment-bank table lines: a hairline under each row, no vertical lines; `top` is the colour of a heading's line
    drawn above the cell instead of under the heading."""
    from lxml import etree

    properties = cell._tc.get_or_add_tcPr()
    for side in ('a:lnL', 'a:lnR', 'a:lnT', 'a:lnB'):
        for old in properties.findall(qn(side)):
            properties.remove(old)
    for side, show, width in (('a:lnL', None, 0), ('a:lnR', None, 0), ('a:lnT', top, 19050), ('a:lnB', colour, weight)):
        line = etree.SubElement(properties, qn(side), w=str(width if show else 0))
        if show:
            etree.SubElement(etree.SubElement(line, qn('a:solidFill')), qn('a:srgbClr'), val=show)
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
    if element.get('left'):  # a comparison reads across: its figures stay beside their words
        numeric = [False] * len(columns)
    if element.get('snapshot'):
        table.cell(0, 0).merge(table.cell(0, len(columns) - 1))
    for c, name in enumerate(columns):
        if element.get('snapshot') and c:
            continue
        _cell(table.cell(0, c), name, theme, theme['background'], theme['heading'], bold=True, right=numeric[c],
              size=element.get('size', 11), header=True)
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            label = element.get('snapshot') and c == 0
            fill = theme['background'] if r % 2 else theme['band']
            if element.get('highlight') == c:  # the latest or projected period stands out
                fill = _mix(fill, theme['accent'], 0.12)
            _cell(table.cell(r, c), value, theme, fill, theme['muted'] if label else theme['text'],
                  bold=bool(label) or bool(element.get('bold_last') and r == len(rows)) or (r - 1) in (element.get('bold_rows') or ()),
                  right=not element.get('snapshot') and numeric[c] and bool(NUMBER_CELL.match(value.strip())),
                  size=element.get('size', 11))
            if element.get('snapshot') and r == 1:  # PowerPoint draws a merged heading's own line under its first column only
                _rules(table.cell(r, c), theme['grid'], top=theme['heading'])


def _number_format(block):
    values = [abs(v) for s in block['series'] for v in s['values'] if v is not None]
    top = max(values, default=0)
    if block.get('format') == 'percent':
        return '0"%"' if all(float(v) == int(v) for v in values) else '0.0"%"'
    symbol = CURRENCY_SYMBOLS.get(block.get('currency') or 'USD', '') if block.get('format') == 'money' else ''
    prefix = f'"{symbol}"' if symbol else ''
    if top >= 1_000_000:
        if any(0 < v < 999_500 for v in values):  # millions beside thousands: each in its own unit ($2.0M, $204K)
            # (written without "<": python-pptx puts a number format into the chart's XML as it is)
            return f'[>=999500]{prefix}#,##0.0,,"M";[>-999500]{prefix}#,##0,"K";-{prefix}#,##0.0,,"M"'
        return f'{prefix}#,##0.0,,"M"'
    if top >= 10_000 and symbol:
        return f'{prefix}#,##0,"K"'
    whole = all(float(v) == int(v) for v in values)
    return f'{prefix}#,##0' if whole else f'{prefix}#,##0.0#'


def _keep_colour_below_zero(series):
    """Each formatted point keeps its colour when negative. PowerPoint otherwise draws it as an empty white box, whatever the
    series says; the series and its points must agree, or LibreOffice draws the column upwards."""
    from lxml import etree

    series.invert_if_negative = False
    for point in series._element.findall(qn('c:dPt')):
        if point.find(qn('c:invertIfNegative')) is None:
            flag = etree.Element(qn('c:invertIfNegative'), val='0')
            point.insert(1, flag)  # right after c:idx, as the schema orders them


def _frame(slide, x, y, w, h, margins=(0.18, 0.18, 0.1, 0.1), anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = anchor
    frame.margin_left, frame.margin_right, frame.margin_top, frame.margin_bottom = (Inches(m) for m in margins)
    return frame


def build_pptx(deal, pages, images=None, theme=None, brand=None):
    """Return (pptx bytes, slide plan). `images` = {'deck': the pictures of collateral.images.pictures_of}; `brand` from
    brand_for()."""
    theme = theme or theme_for(deal.organization)
    if 'dark' not in theme:
        theme = finish_theme({**DEFAULT_THEME, **theme})
    brand = brand if brand is not None else brand_for(deal.organization)
    from .deck import picture_bytes, plan_deck
    from .drawing import ROLES, draw, tokens

    pictures = (images or {}).get('deck') or {}
    plan = plan_deck(deal, pages, pictures, brand, theme)
    colours, shown = tokens(theme), picture_bytes(pictures, brand)
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Inches(WIDTH), Inches(HEIGHT)
    blank = presentation.slide_layouts[6]
    appendix = {'text': _textbox, 'qa': _qa, 'table': _table}  # the seller's answers keep their own running columns
    for spec in plan:
        slide = presentation.slides.add_slide(blank)
        background = slide.background.fill
        background.solid()
        background.fore_color.rgb = _rgb(theme['background'])
        for element in spec['elements']:
            if element['role'] in ROLES:
                shape = draw(slide, element, colours, shown)
                if shape is not None and hasattr(shape, 'name'):
                    shape.name = element['name']
            else:
                appendix[element['role']](slide, element, theme)
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue(), plan
