"""Seller Interview Word round trip in the layout of the client's sample "Seller Interview - Direct Peptides" (pictures
as standalone exhibits follow the "Rapid Radios" sample):

- Letter, 0.7" margins (0.65" at the bottom), Aptos (Calibri where Aptos is missing). No cover page, no contents page
  and no running header; a centred footer on every page: "{mark} | Seller Interview Workbook | {company}".
- Page 1 opens with a right-aligned title block (the brand mark, "Seller Interview Workbook"), a rule, and the steps
  for completing the workbook as grey paragraphs.
- Numbered sections ("1. General Information"), some with a grey introduction. Questions (kind "question") are rows
  of a "Question / Diligence Topic | Seller Response" table with numbered questions ("1.2<tab>"); its header row
  repeats at the top of every page.
- Tables, charts, pictures and notes are standalone full-width blocks between the question tables. A block ends the
  question table and the next question starts a new one, header row included. A table, chart or picture opens with
  a caption ("Table 1.10 · Top suppliers", "Chart 1.11 · Revenue by year", "Picture · Shop floor"); a table is a Word
  table of its columns and rows; a chart adds a "Chart: <type>" line and its picture above its data table; a note is
  one grey paragraph.
- Each question row, caption and note carries the question's q_<id> bookmark (row_tag), so a workbook sent back is
  matched by question rather than by wording.

Suggested answers carry a SUGGESTED_LABEL line; the importer removes it again, and the question numbers. The importer
also reads the older layouts, where notes, pictures, tables and charts were rows of the question table ("Note: ",
"Image: ", "Chart: " labels), and returns each standalone block as the same item such a row gives."""
import io
import json
import re
from datetime import date

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor, Twips

from .blocks import answerable, tabular
from .services import INDUSTRY_SECTION, TAILORED_SECTION

TITLE = 'Seller Interview Workbook'
HEADER_LEFT = 'Question / Diligence Topic'
HEADER_RIGHT = 'Seller Response'
SUGGESTED_LABEL = 'SUGGESTED — PLEASE CONFIRM'
# The row label of a block with nothing to answer in the older layout; the import reads the block kind back from it.
CONTENT_LABELS = {'note': 'Note: ', 'image': 'Image: '}
STANDALONE_KINDS = ('note', 'table', 'chart', 'image')  # blocks between the question tables, not rows of them
CAPTION_WORDS = {'table': 'Table', 'chart': 'Chart', 'image': 'Picture'}
ROW_TAG = 'q_'  # + the question id's 32 hex digits: a bookmark name (Word allows 40 characters)
ROW_TAG_IDS = 10000  # bookmark ids of the row tags
PICTURE_MAX_WIDTH, PICTURE_MAX_HEIGHT = 6.5, 4.5  # inches: a picture block, within the 7.1" text width
EMPTY_ROWS = 3  # rows of a table block that has none yet, for the seller to fill
SECTION_RE = re.compile(r'^\s*\d+\.\s+(.*)$')
QUESTION_NUMBER_RE = re.compile(r'^\d+\.\d+\t')  # "1.2<tab>" before each question in the exported workbook
# "N/A", "N/A - reason", "n/a: reason", "Not applicable – reason" in a Seller Response cell or under a caption.
NA_RE = re.compile(r'^\s*(?:n/?a|not\s+applicable)(?![\w/])\s*[-–—:.,]?\s*(.*)$', re.IGNORECASE | re.DOTALL)
# A chart's answer as the importer gives it: "Chart: <type>", then its rows as "a | b" lines.
CHART_LABEL = 'Chart: '
CHART_LABEL_RE = re.compile(r'^\s*chart\s*:[ \t]*([A-Za-z]*)[ \t]*(?:\n|$)', re.IGNORECASE)
# A block's caption: "Table 1.10 · Top suppliers", "Chart 1.11", "Picture · Shop floor", "Table 1.12 (optional)".
CAPTION_RE = re.compile(r'^\s*(Table|Chart|Picture)(?:\s+\d+\.\d+)?(?:\s*·\s*(.*?))?(\s*\(optional\))?\s*$', re.DOTALL)
CAPTION_KINDS = {word: kind for kind, word in CAPTION_WORDS.items()}

FONT, FALLBACK_FONT = 'Aptos', 'Calibri'
APTOS_PANOSE = '020B0004020202020204'  # a sans-serif: what Word substitutes for Aptos where it is not installed
INK = '222222'
GREY = '5A5A5A'
NUMBER_GREY = '7A8691'
DEFAULT_PRIMARY = '1F4E79'
HEAD_FILL = 'EAF0F8'
QUESTION_FILL = 'FFFFFF'
RESPONSE_FILL = 'F8F9FB'
BORDER = 'CFD8E5'
LABEL_COLOR = '9A5B13'  # the suggestion label
TEXT_WIDTH = 10224  # twips: 7.1" between 0.7" margins
QUESTION_WIDTH, RESPONSE_WIDTH = 5752, 4472  # 56.25% | 43.75%
CELL_PAD, CELL_PAD_BOTTOM = 120, 160  # twips of padding inside a question row's cells (bottom: a little more)
HEAD_PAD, GRID_PAD = 100, 80  # top and bottom padding of a header row and of a table block's rows
NUMBER_INDENT = Inches(0.42)  # room for "10.12" before a question
SECTION_INTROS = {TAILORED_SECTION: 'Questions prepared for {company} in particular.',
                  INDUSTRY_SECTION: 'Questions about the industry and market the business operates in.'}
# Brands whose name is a registered mark; others use listing_rules['brand_mark'] or their plain name.
REGISTERED_BRANDS = {'Website Closers', 'SellerForce'}
# OOXML child order: what may follow w:pBdr in w:pPr, w:outlineLvl in w:pPr, w:cantSplit and w:tblHeader in w:trPr.
AFTER_BORDERS = ('w:shd', 'w:tabs', 'w:suppressAutoHyphens', 'w:kinsoku', 'w:wordWrap', 'w:overflowPunct',
                 'w:topLinePunct', 'w:autoSpaceDE', 'w:autoSpaceDN', 'w:bidi', 'w:adjustRightInd', 'w:snapToGrid',
                 'w:spacing', 'w:ind', 'w:contextualSpacing', 'w:mirrorIndents', 'w:suppressOverlap', 'w:jc',
                 'w:textDirection', 'w:textAlignment', 'w:textboxTightWrap', 'w:outlineLvl', 'w:divId', 'w:cnfStyle',
                 'w:rPr', 'w:sectPr', 'w:pPrChange')
AFTER_OUTLINE = ('w:divId', 'w:cnfStyle', 'w:rPr', 'w:sectPr', 'w:pPrChange')
AFTER_CANT_SPLIT = ('w:trHeight', 'w:tblHeader', 'w:tblCellSpacing', 'w:jc', 'w:hidden', 'w:ins', 'w:del',
                    'w:trPrChange')
AFTER_TABLE_HEADER = AFTER_CANT_SPLIT[2:]


def brand_mark(organization):
    mark = str((organization.listing_rules or {}).get('brand_mark') or '').strip()
    if mark:
        return mark
    return f'{organization.name}®' if organization.name in REGISTERED_BRANDS else organization.name


def brand_primary(organization):
    """The brand's approved primary colour (owner console CIM theme), else the examples' navy."""
    theme = (organization.writing_rules or {}).get('cimTheme') or {}
    value = str(theme.get('primary') or '').lstrip('#')
    return value.upper() if re.fullmatch(r'[0-9A-Fa-f]{6}', value) else DEFAULT_PRIMARY


def text_on(fill):
    """White text on a dark fill, else the ink colour (WCAG contrast 4.5:1 for white)."""
    def channel(value):
        value = int(value, 16) / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    luminance = sum(weight * channel(fill[i:i + 2]) for weight, i in ((0.2126, 0), (0.7152, 2), (0.0722, 4)))
    return 'FFFFFF' if 1.05 / (luminance + 0.05) >= 4.5 else INK


def workbook_details(interview):
    """What the workbook says about itself, from one place for the Word file and the editor and seller pages: brand
    mark and colour, company, how to complete the workbook (the Word file's title block and footer use these), and
    the deal's details, subtitle and confidentiality note (kept for the pages; the Word file has no cover now)."""
    deal, today = interview.deal, date.today()
    organization = deal.organization
    broker = deal.broker.full_name or deal.broker.email
    contact = f' · {deal.broker.email}' if deal.broker.full_name else ''
    return {
        'mark': brand_mark(organization),
        'primary': brand_primary(organization),
        'company': deal.company_name,
        'subtitle': ' · '.join(filter(None, [deal.industry, today.strftime('%B %Y')])),
        'details': [('Prepared for', deal.owner_name), ('Prepared by', f'{broker}{contact}'),
                    ('Brokerage', organization.name), ('Deal reference', deal.code),
                    ('Version', f'Version {interview.version} · {today:%B} {today.day}, {today.year}'),
                    ('Business', ' · '.join(filter(None, [deal.industry, deal.website])))],
        'broker': broker,
        'steps': [
            'Answer each question in the Seller Response column, in as much detail as you can. Rows grow as you type.',
            f'Answers marked "{SUGGESTED_LABEL}" were drafted from information already shared with your broker. Check '
            'each one and correct anything that is inaccurate. To accept a suggestion as written, delete the '
            f'"{SUGGESTED_LABEL}" line above it; a suggestion that still carries that line stays unconfirmed.',
            'If a question does not apply, write "N/A - " followed by a short reason. Questions marked (optional) may '
            'be left blank.',
            f'Keep the questions and the tables as they are, and return the completed workbook to {broker}.',
        ],
        'note': f'Confidential. Prepared by {organization.name} for {deal.owner_name}. Please do not forward this '
                'workbook outside your advisory team.',
        'version': interview.version,
    }


def workbook_payload(interview):
    """The workbook's design for the editor and seller pages (JSON): the Word file's brand, colours, steps and
    section introductions, so the pages on screen look like the file."""
    book = workbook_details(interview)
    return {**book, 'primary': f"#{book['primary']}", 'onPrimary': f"#{text_on(book['primary'])}",
            'details': [{'label': label, 'value': value} for label, value in book['details']],
            'intros': {title: intro.format(company=book['company']) for title, intro in SECTION_INTROS.items()}}


# ---- writing ------------------------------------------------------------------------------------------------------

def _element(tag, **attributes):
    element = OxmlElement(tag)
    for name, value in attributes.items():
        element.set(qn(f'w:{name}'), str(value))
    return element


def _insert(parent, element, successors):
    """Insert element before the first existing successor (OOXML child order), else append it."""
    for child in parent:
        if child.tag in {qn(tag) for tag in successors}:
            child.addprevious(element)
            return element
    parent.append(element)
    return element


def _replace(properties, element, successors):
    """Set the one child of this tag (removing an earlier one), in OOXML order."""
    for old in properties.findall(element.tag):
        properties.remove(old)
    return _insert(properties, element, successors)


def _shade(cell, fill):
    _replace(cell._tc.get_or_add_tcPr(), _element('w:shd', val='clear', color='auto', fill=fill),
             ('w:noWrap', 'w:tcMar', 'w:textDirection', 'w:tcFitText', 'w:vAlign', 'w:hideMark'))


def _margins(cell, top, bottom, side=CELL_PAD):
    margins = _element('w:tcMar')
    for edge, value in (('top', top), ('left', side), ('bottom', bottom), ('right', side)):
        margins.append(_element(f'w:{edge}', w=value, type='dxa'))
    _replace(cell._tc.get_or_add_tcPr(), margins, ('w:textDirection', 'w:tcFitText', 'w:vAlign', 'w:hideMark'))


def _font_fallback(document):
    """Name Calibri as Aptos's alternative in the font table, with Aptos's family and PANOSE class, so a Word without
    Aptos shows Calibri (or a sans-serif like it) rather than its default font."""
    from lxml import etree

    part = next((p for p in document.part.package.iter_parts() if p.partname == '/word/fontTable.xml'), None)
    if part is None:
        return
    fonts = etree.fromstring(part.blob)
    if any(font.get(qn('w:name')) == FONT for font in fonts.findall(qn('w:font'))):
        return
    font = _element('w:font', name=FONT)
    for tag, value in (('w:altName', FALLBACK_FONT), ('w:panose1', APTOS_PANOSE), ('w:charset', '00'),
                       ('w:family', 'swiss'), ('w:pitch', 'variable')):
        font.append(_element(tag, val=value))
    fonts.append(font)
    part._blob = etree.tostring(fonts, xml_declaration=True, encoding='UTF-8', standalone=True)


def _styles(document, primary):
    styles = document.styles
    normal = styles['Normal']
    normal.font.name, normal.font.size, normal.font.color.rgb = FONT, Pt(10), RGBColor.from_string(INK)
    fonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
    fonts.set(qn('w:eastAsia'), FONT)
    fonts.set(qn('w:cs'), FONT)
    normal.paragraph_format.space_after = Pt(4)
    normal.paragraph_format.line_spacing = 1.1

    def add(name, size, color=INK, bold=False, after=0, before=0, keep=False, align=None):
        style = styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = normal
        style.font.size, style.font.color.rgb, style.font.bold = Pt(size), RGBColor.from_string(color), bold
        form = style.paragraph_format
        form.space_after, form.space_before, form.keep_with_next = Pt(after), Pt(before), keep or None
        if align is not None:
            form.alignment = align
        return style

    add('Workbook Title', 20, primary, bold=True, align=WD_ALIGN_PARAGRAPH.RIGHT)
    add('Workbook Rule', 10, after=3)
    add('Workbook Step', 10, GREY, after=2)
    section = add('Workbook Section', 12.5, primary, bold=True, after=3, before=12, keep=True)
    # Outline level 1: the sections are listed in Word's navigation pane (the workbook has no contents page).
    _insert(section.element.get_or_add_pPr(), _element('w:outlineLvl', val=0), AFTER_OUTLINE)
    add('Workbook Intro', 10.5, GREY, after=4, keep=True)
    add('Workbook Table Head', 9, INK, bold=True)
    add('Workbook Question', 9.5)
    add('Workbook Answer', 9.5)
    add('Workbook Label', 8, GREY, after=2, keep=True)  # "Chart: <type>"; the suggestion label (with its own colour)
    add('Workbook Note', 10.5, GREY, after=6, before=6)
    add('Workbook Caption', 10, after=4, before=10, keep=True)
    add('Workbook Figure', 10, after=6, before=2, align=WD_ALIGN_PARAGRAPH.CENTER)
    add('Workbook Spacer', 6).paragraph_format.line_spacing = 1.0  # keeps a table block apart from the next table
    add('Workbook Footer', 8.5, GREY, align=WD_ALIGN_PARAGRAPH.CENTER)


def _run(paragraph, text, size=None, color=None, bold=None, italic=None):
    run = paragraph.add_run(text)
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    run.bold, run.italic = bold, italic
    return run


def _bookmark(paragraph, name, number):
    """A bookmark at the paragraph's start (the row tag a workbook sent back is matched by)."""
    start = _element('w:bookmarkStart', id=number, name=name)
    properties = paragraph._p.pPr
    if properties is not None:
        properties.addnext(start)
    else:
        paragraph._p.insert(0, start)
    paragraph._p.append(_element('w:bookmarkEnd', id=number))


def _page_setup(document, book):
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin, section.bottom_margin = Inches(0.7), Inches(0.65)
    section.left_margin = section.right_margin = Inches(0.7)
    section.header_distance, section.footer_distance = Inches(0.35), Inches(0.3)
    footer = section.footer.paragraphs[0]
    footer.style = document.styles['Workbook Footer']
    footer.add_run(f"{book['mark']} | {TITLE} | {book['company']}")


def _title_block(document, book):
    """Page 1, above the first section: brand mark and title on the right, a rule, how to complete the workbook."""
    for text in (book['mark'], TITLE):
        document.add_paragraph(text, style='Workbook Title')
    rule = document.add_paragraph(style='Workbook Rule')
    borders = _element('w:pBdr')
    borders.append(_element('w:bottom', val='single', sz=12, space=1, color='auto'))
    _insert(rule._p.get_or_add_pPr(), borders, AFTER_BORDERS)
    steps = book['steps']
    for number, step in enumerate(steps, start=1):
        line = document.add_paragraph(f'{number}. {step}', style='Workbook Step')
        if number == len(steps):
            line.paragraph_format.space_after = Pt(10)


def _sections(interview):
    sections = []
    for question in interview.questions.all():
        if not sections or sections[-1][0] != question.section_title:
            sections.append((question.section_title, []))
        sections[-1][1].append(question)
    return sections


def _frame(table, widths):
    """A fixed-width table at the full text width with the workbook's borders. Word (in the Word 2010 compatibility
    mode python-docx writes) draws a table's left border its first cell's left padding before the margin: the table
    is indented by that, so it lines up with the text above it."""
    table.autofit = False
    properties = table._tbl.tblPr
    size = properties.find(qn('w:tblW'))
    if size is not None:
        size.set(qn('w:w'), str(sum(widths)))
        size.set(qn('w:type'), 'dxa')
    _insert(properties, _element('w:tblInd', w=CELL_PAD, type='dxa'),
            ('w:tblBorders', 'w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook'))
    lines = _element('w:tblBorders')
    for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        lines.append(_element(f'w:{side}', val='single', sz=6, space=0, color=BORDER))
    _insert(properties, lines, ('w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook'))  # autofit off: fixed layout
    for column, width in zip(table.columns, widths):
        column.width = Twips(width)


def _cell(cell, width, fill, top=CELL_PAD, bottom=CELL_PAD_BOTTOM, style='Workbook Answer'):
    cell.width = Twips(width)
    _shade(cell, fill)
    _margins(cell, top, bottom)
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
    cell.paragraphs[0].style = style
    return cell


def _whole(row):
    """A row never breaks across pages."""
    _insert(row._tr.get_or_add_trPr(), _element('w:cantSplit'), AFTER_CANT_SPLIT)


def _head_row(row, labels, widths):
    """A header row (light fill, bold ink), repeated at the top of every page the table runs onto."""
    _whole(row)
    _insert(row._tr.get_or_add_trPr(), _element('w:tblHeader'), AFTER_TABLE_HEADER)
    for cell, width, label in zip(row.cells, widths, labels):
        _cell(cell, width, HEAD_FILL, top=HEAD_PAD, bottom=HEAD_PAD, style='Workbook Table Head')
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        if label:
            cell.paragraphs[0].add_run(label)


def _question_table(document):
    widths = (QUESTION_WIDTH, RESPONSE_WIDTH)
    table = document.add_table(rows=1, cols=2)
    _frame(table, widths)
    _head_row(table.rows[0], (HEADER_LEFT, HEADER_RIGHT), widths)
    return table


def row_tag(question):
    """The bookmark that marks a row, caption or note as this question's, so a workbook sent back is matched by
    question, not by wording (two pictures without a caption, a question reworded in Word)."""
    return f'{ROW_TAG}{question.id.hex}'


def picture_width(size):
    """Inches across for a picture block: the most the page allows (6.5"), less for a tall picture, so it is at most
    4.5" tall and keeps its shape."""
    width, height = size or (4, 3)
    return min(PICTURE_MAX_WIDTH, PICTURE_MAX_HEIGHT * width / max(height, 1))


def _picture(document, question):
    """A picture block's picture, centred under its caption."""
    from collateral.images import picture_size
    from deals.storage import file_path

    stored = question.attachment
    if stored is None or stored.deleted_at:
        return
    size = (question.settings or {}).get('imageSize') or picture_size(stored)  # the size read when it was placed
    figure = document.add_paragraph(style='Workbook Figure')
    try:
        path = file_path(stored)
        figure.add_run().add_picture(str(path), width=Inches(picture_width(size)))
    except (OSError, ValueError):  # a missing or unreadable file: the block keeps its caption only
        figure._p.getparent().remove(figure._p)


def _question_row(table, question, number, tag_id):
    row = table.add_row()
    _whole(row)
    left = _cell(row.cells[0], QUESTION_WIDTH, QUESTION_FILL, style='Workbook Question')
    right = _cell(row.cells[1], RESPONSE_WIDTH, RESPONSE_FILL)
    prompt = left.paragraphs[0]
    _bookmark(prompt, row_tag(question), tag_id)
    form = prompt.paragraph_format
    form.left_indent, form.first_line_indent = NUMBER_INDENT, -NUMBER_INDENT  # the number hangs before the question
    form.tab_stops.add_tab_stop(NUMBER_INDENT)
    _run(prompt, number, 8.5, NUMBER_GREY)
    prompt.add_run('\t')
    prompt.add_run(question.prompt)
    if not question.is_required:
        _run(prompt, ' (optional)', 8.5, GREY)
    response = right.paragraphs[0]
    if question.answer_state == 'not_applicable':
        response.add_run(_na_text(question))
        return
    text = answer_text(question)
    if text and is_suggestion(question):
        response.style = 'Workbook Label'
        _run(response, SUGGESTED_LABEL, 7.5, LABEL_COLOR, bold=True)
        _run(right.add_paragraph(style='Workbook Answer'), text, italic=True)
    elif text:
        response.add_run(text)


def _na_text(question):
    return 'N/A' + (f' - {question.na_reason}' if question.na_reason else '')


def _caption(document, question, number, primary, tag_id):
    """"Table 1.10 · Top suppliers", "Chart 1.11 · Revenue by year", "Picture · Shop floor": the block's kind (and
    number, for a block the seller answers), then its text; the question's bookmark is on it."""
    caption = document.add_paragraph(style='Workbook Caption')
    _bookmark(caption, row_tag(question), tag_id)
    word = CAPTION_WORDS[question.kind]
    _run(caption, f'{word} {number}' if answerable(question.kind) else word, color=primary, bold=True)
    if (question.prompt or '').strip():
        _run(caption, ' · ', color=GREY)
        _run(caption, question.prompt, bold=True)
    if answerable(question.kind) and not question.is_required:
        _run(caption, ' (optional)', color=GREY)


def _rows(question):
    """A table block's rows as lists of text: its JSON rows, or "a | b" lines for an answer that is not JSON."""
    try:
        rows = json.loads(question.answer or '[]')
    except ValueError:
        rows = [line.split('|') for line in (question.answer or '').splitlines()]
    if not isinstance(rows, list):
        return []
    rows = [['' if cell is None else str(cell).strip() for cell in row] for row in rows if isinstance(row, list)]
    return [row for row in rows if any(row)]


def _data_table(document, question):
    """A table block's grid: equal columns at the full width, a header row of its columns, one row per answer row
    (EMPTY_ROWS empty rows when it has none)."""
    columns = [str(column) for column in question.columns or []]
    count = max(len(columns), 1)
    widths = [TEXT_WIDTH // count] * (count - 1) + [TEXT_WIDTH - TEXT_WIDTH // count * (count - 1)]
    table = document.add_table(rows=0, cols=count)
    _frame(table, widths)
    if columns:
        _head_row(table.add_row(), columns, widths)
    for values in _rows(question) or [[]] * EMPTY_ROWS:
        row = table.add_row()
        _whole(row)
        for cell, width, value in zip(row.cells, widths, values + [''] * count):
            _cell(cell, width, RESPONSE_FILL, top=GRID_PAD, bottom=GRID_PAD)
            if value:
                cell.paragraphs[0].add_run(value)


def _block(document, question, number, primary, tag_id):
    """A note, table, chart or picture at the full text width, between question tables. True when it ends with a
    table (the next question table must not touch it, or Word joins the two)."""
    from .charts import CHART_WIDTH, chart_png, chart_type_of, describe

    if question.kind == 'note':
        note = document.add_paragraph(style='Workbook Note')
        _bookmark(note, row_tag(question), tag_id)
        note.add_run(question.prompt or '')
        return False
    _caption(document, question, number, primary, tag_id)
    if question.kind == 'image':
        _picture(document, question)
        return False
    if question.kind == 'chart':
        document.add_paragraph(f'{CHART_LABEL}{chart_type_of(question)}', style='Workbook Label')
    if question.answer_state == 'not_applicable':
        document.add_paragraph(_na_text(question), style='Workbook Answer').paragraph_format.keep_with_next = True
    picture = chart_png(question) if question.kind == 'chart' else None
    if picture:
        figure = document.add_paragraph(style='Workbook Figure')
        figure.paragraph_format.keep_with_next = True
        shape = figure.add_run().add_picture(io.BytesIO(picture), width=Inches(CHART_WIDTH))
        shape._inline.docPr.set('descr', describe(question)[:500])
    _data_table(document, question)
    return True


def export_interview(interview):
    """Return .docx bytes for an interview (questions ordered as stored)."""
    deal, book = interview.deal, workbook_details(interview)
    primary = book['primary']
    document = Document()
    _font_fallback(document)
    _styles(document, primary)
    _page_setup(document, book)
    _title_block(document, book)
    tags = 0
    for number, (title, questions) in enumerate(_sections(interview), start=1):
        heading = document.add_paragraph(f'{number}. {title}', style='Workbook Section')
        if number == 1:
            heading.paragraph_format.space_before = Pt(0)
        intro = SECTION_INTROS.get(title)
        if intro:
            document.add_paragraph(intro.format(company=deal.company_name), style='Workbook Intro')
        table, asked, after_table = None, 0, False
        for question in questions:
            if answerable(question.kind):
                asked += 1
            tags += 1
            if question.kind in STANDALONE_KINDS:
                table = None  # the next question starts a new question table, with its header row
                after_table = _block(document, question, f'{number}.{asked}', primary, ROW_TAG_IDS + tags)
                continue
            if table is None:
                if after_table:
                    document.add_paragraph(style='Workbook Spacer')
                table, after_table = _question_table(document), False
            _question_row(table, question, f'{number}.{asked}', ROW_TAG_IDS + tags)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


# ---- reading ------------------------------------------------------------------------------------------------------

def paragraph_text(paragraph):
    """A paragraph's text with its line breaks and tabs (python-docx writes '\\n' in a cell as <w:br/>)."""
    parts = []
    for run in paragraph.iter(qn('w:r')):  # runs only: a w:tab in the paragraph properties is a tab stop
        for node in run:
            tag = node.tag.rsplit('}', 1)[-1]
            if tag == 't':
                parts.append(node.text or '')
            elif tag in ('br', 'cr'):
                parts.append('\n')
            elif tag == 'tab':
                parts.append('\t')
    return ''.join(parts)


def _cells(row):
    """The text of a table row's own cells (a table pasted inside a cell becomes lines of that cell)."""
    return ['\n'.join(paragraph_text(p) for p in cell.iter(qn('w:p'))).strip() for cell in row.findall(qn('w:tc'))]


def _drawings(element):
    return len(list(element.iter(qn('w:drawing'))))


def _is_header(row):
    """A table row marked to repeat at the top of each page: a table block's header row (its columns)."""
    mark = row.find(f"{qn('w:trPr')}/{qn('w:tblHeader')}")
    return mark is not None and mark.get(qn('w:val'), 'true') not in ('0', 'false', 'off')


def is_suggestion(question):
    """An unconfirmed answer the seller did not write (intake, AI draft, broker): printed under SUGGESTED_LABEL."""
    return (question.kind == 'question' and question.answer_state == 'prefilled'
            and not (question.prefill_source or '').startswith('Seller'))


def _without_label(answer):
    """(answer without the suggestion label, whether the label was still there)."""
    lines = answer.split('\n')
    if lines and lines[0].strip() == SUGGESTED_LABEL:
        return '\n'.join(lines[1:]).strip(), True
    return answer, False


def _item(section, text, answer, kind, required, tags, pictures):
    """One imported row. `answer` is the Seller Response as text: the suggestion label is removed, and an N/A answer
    gives an empty answer plus notApplicable/naReason."""
    answer, suggested = _without_label(answer)
    na = NA_RE.match(answer)
    return {'section': section, 'text': text, 'answer': '' if na else answer, 'required': required, 'kind': kind,
            'notApplicable': bool(na), 'naReason': na.group(1).strip() if na else '', 'suggested': suggested,
            'tag': next((t[len(ROW_TAG):] for t in tags if t.startswith(ROW_TAG)), ''),
            'pictures': pictures, 'chart': bool(CHART_LABEL_RE.match(answer))}


def _table_rows(table, section):
    """The rows of a question table. In the older layout a note ("Note: ..."), a picture ("Image: ...") and a table
    or chart (its rows as "a | b" lines, under "Chart: <type>" for a chart) were rows of it too."""
    items = []
    for row in table.findall(qn('w:tr'))[1:]:
        cells = _cells(row)
        if len(cells) < 2 or not cells[0]:
            continue
        prompt = QUESTION_NUMBER_RE.sub('', cells[0], count=1)
        # A picture without a caption reads "Image:" (the cell text is trimmed).
        kind = next((k for k, label in CONTENT_LABELS.items() if prompt.startswith(label) or prompt == label.strip()),
                    'question')
        required = not prompt.endswith(' (optional)')
        label = CONTENT_LABELS.get(kind, '')
        prompt = '' if prompt == label.strip() else prompt.removeprefix(label).removesuffix(' (optional)')
        tags = [b.get(qn('w:name')) or '' for b in row.iter(qn('w:bookmarkStart'))]
        cells_xml = row.findall(qn('w:tc'))
        items.append(_item(section, prompt, cells[1], kind, required, tags,
                           _drawings(cells_xml[1]) if len(cells_xml) > 1 else 0))
    return items


class _Block:
    """A standalone table, chart or picture being read: its caption, then what follows it until the next caption,
    note, section heading or question table. It comes back as the item the older layout's row for it gave."""

    def __init__(self, section, text, caption, tags, pictures):
        self.section, self.tags, self.pictures = section, tags, pictures
        if caption:
            self.kind = CAPTION_KINDS[caption.group(1)]
            self.text, self.optional = (caption.group(2) or '').strip(), bool(caption.group(3))
        else:  # a caption reworded in Word: what follows it tells its kind
            self.kind, self.optional = None, text.endswith(' (optional)')
            self.text = text.removesuffix(' (optional)').strip()
        self.chart_type, self.na, self.lines, self.has_table = None, '', [], False

    def paragraph(self, text, pictures):
        self.pictures += pictures
        label = CHART_LABEL_RE.match(text)
        if label and self.chart_type is None:
            self.chart_type = label.group(1)
        elif not label and not self.na and NA_RE.match(text):
            self.na = text

    def table(self, rows, pictures):
        """Its rows as "a | b" lines, the header row's first. A table with nothing under its header gives no lines,
        as an emptied cell of the older layout did: a chart emptied in Word keeps its rows (cell_answer)."""
        self.pictures += pictures
        if self.has_table:
            return  # only the first table after the caption is the block's
        self.has_table = True
        lines = []
        for index, row in enumerate(rows):
            cells = [re.sub(r'\s*\n\s*', ' ', cell) for cell in _cells(row)]
            if any(cells):
                lines.append((index == 0 and _is_header(row), ' | '.join(cells)))
        if any(not header for header, _ in lines):
            self.lines = [line for _, line in lines]

    def item(self):
        kind = self.kind or ('chart' if self.chart_type is not None else 'table' if self.has_table
                             else 'image' if self.pictures else 'table')
        if kind == 'image':
            return _item(self.section, self.text, '', 'image', True, self.tags, self.pictures)
        answer = self.na or '\n'.join(self.lines)
        if kind == 'chart':
            answer = f"{CHART_LABEL}{self.chart_type or ''}\n{answer}".strip()
        # Kind "question", as a table's or chart's row was: the question it is matched to says which block it is.
        return _item(self.section, self.text, answer, 'question', not self.optional, self.tags, self.pictures)


def import_interview(data):
    """Parse a workbook back into [{'section', 'text', 'answer', 'required', 'kind', 'notApplicable', 'naReason',
    'suggested', 'tag', 'pictures', 'chart'}], in document order.

    Questions come from tables whose first row is the "Question / Diligence Topic | Seller Response" header (every
    layout has it), so a table pasted elsewhere is ignored. A standalone block opens with its caption (style
    "Workbook Caption", or a paragraph with a q_ bookmark reading "Table 1.2 · ...", "Chart 1.3 · ...",
    "Picture · ...") and runs to the next caption, note, section heading or question table: in it a "Chart: <type>"
    line gives the chart type, an "N/A - reason" line marks it not applicable, the first other table gives its rows
    (none when nothing is under its header row, so a chart emptied in Word keeps its rows) and drawings count as its
    pictures. A "Workbook Note" paragraph with a q_ bookmark is a note. Each block comes back as the item its row in
    the older layout gave (a table or chart as kind 'question' with "a | b" lines, a chart's under "Chart: <type>"),
    and those older rows ("Note: ", "Image: ", "Chart: ") are read as before. The suggestion label and question
    numbers are removed; an N/A answer gives an empty answer plus notApplicable/naReason.
    Raises ValueError if no rows are found."""
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several types for non-docx input
        raise ValueError('The file is not a readable Word (.docx) document') from exc

    style_names = {style.style_id: style.name for style in document.styles}

    def style_of(paragraph):
        style = paragraph.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
        return style_names.get(style.get(qn('w:val')), '') if style is not None else ''

    items, section, block, loose_tags = [], 'Company questionnaire', None, []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'bookmarkStart':  # Word may put a bookmark that starts a paragraph just before it
            loose_tags.append(child.get(qn('w:name')) or '')
            continue
        if tag == 'p':
            tags = loose_tags + [b.get(qn('w:name')) or '' for b in child.iter(qn('w:bookmarkStart'))]
            loose_tags = []
            text, style = paragraph_text(child).strip(), style_of(child)
            tagged = any(t.startswith(ROW_TAG) for t in tags)
            caption = CAPTION_RE.match(text)
            heading = SECTION_RE.match(text) if style != 'Workbook Step' else None
            if (style == 'Workbook Note' and tagged) or style == 'Workbook Caption' or (tagged and caption) or heading:
                if block is not None:
                    items.append(block.item())
                block = None
            if style == 'Workbook Note' and tagged:
                items.append(_item(section, text, '', 'note', True, tags, _drawings(child)))
            elif style == 'Workbook Caption' or (tagged and caption):
                block = _Block(section, text, caption, tags, _drawings(child))
            elif heading:
                section = heading.group(1).strip()[:200]
            elif block is not None:
                block.paragraph(text, _drawings(child))
        elif tag == 'tbl':
            loose_tags = []
            rows = child.findall(qn('w:tr'))
            if rows and (_cells(rows[0]) or [''])[0] == HEADER_LEFT:
                if block is not None:
                    items.append(block.item())
                block = None
                items += _table_rows(child, section)
            elif block is not None:
                block.table(rows, _drawings(child))
    if block is not None:
        items.append(block.item())
    if not items:
        raise ValueError('No interview questions were found. Use the two-column workbook format from "Download Word".')
    return items


def norm_text(text):
    return ' '.join(str(text or '').lower().split())


def added_pictures(rows):
    """Pictures put into the workbook in Word (in a row or block that is not a picture block; a chart has its own).
    They are not imported."""
    return sum(max(0, row.get('pictures', 0) - (1 if row.get('chart') else 0)) for row in rows if row['kind'] != 'image')


def match_rows(questions, rows):
    """Pair imported rows with questions: by the row's tag (the question it was exported for), else by section and
    text, else by text when only one question has it, else by position when the lists line up. Returns
    [(row, question or None)]; a question is paired at most once."""
    by_key, by_text, by_tag = {}, {}, {question.id.hex: question for question in questions}
    for question in questions:
        by_key.setdefault((norm_text(question.section_title), norm_text(question.prompt)), question)
        by_text.setdefault(norm_text(question.prompt), []).append(question)
    same_order = len(rows) == len(questions)
    pairs, used = [], set()
    for index, row in enumerate(rows):
        question = by_tag.get(row.get('tag') or '')
        if question is not None and question.id in used:
            question = None  # a row copied in Word carries the same tag: the first copy is the question's
        if question is None:
            question = by_key.get((norm_text(row['section']), norm_text(row['text'])))
        if question is None and len(by_text.get(norm_text(row['text']), [])) == 1:
            question = by_text[norm_text(row['text'])][0]
        if question is None and same_order:
            question = questions[index]
        if question is not None and question.id in used:
            question = None
        if question is not None:
            used.add(question.id)
        pairs.append((row, question))
    return pairs


def table_answer(question, text):
    """A table comes back as "a | b" lines (see answer_text); store it as JSON rows again."""
    rows = [[cell.strip() for cell in line.split('|')] for line in text.splitlines() if line.strip()]
    if rows and question.columns and [norm_text(c) for c in rows[0]] == [norm_text(c) for c in question.columns]:
        rows = rows[1:]
    width = max(len(question.columns or []), 1)
    rows = [(row + [''] * width)[:width] for row in rows if any(row)]
    return json.dumps(rows) if rows else ''


def chart_cell(text):
    """(a chart's text without its "Chart: <type>" line, the chart type it names or None)."""
    from .blocks import CHART_TYPES

    match = CHART_LABEL_RE.match(text or '')
    if not match:
        return (text or '').strip(), None
    named = match.group(1).lower()
    return text[match.end():].strip(), named if named in CHART_TYPES else None


def as_chart_row(row):
    """An imported row matched to a chart: its "Chart: <type>" line read and removed, then N/A read from the rest
    (import_interview cannot, since only the question says the row is a chart)."""
    if row['notApplicable']:
        return {**row, 'chartType': None}
    text, named = chart_cell(row['answer'])
    na = NA_RE.match(text)
    return {**row, 'answer': '' if na else text, 'notApplicable': bool(na), 'naReason': na.group(1).strip() if na else '',
            'chartType': named}


def cell_answer(question, text):
    """The stored answer for an imported Seller Response: the current answer when the text still shows it unchanged
    (so its state and source stay) or is a chart left without rows, a table's rows as JSON again, otherwise the
    text."""
    text = text.strip()
    if question.kind == 'chart':
        text = chart_cell(text)[0]
        if not text:
            return question.answer or ''  # an emptied chart never erases the chart's rows
    if text == answer_text(question).strip():
        return question.answer or ''
    return table_answer(question, text) if tabular(question.kind) else text


def answer_text(question):
    """Plain text for a Seller Response. A table answer (JSON rows) becomes one line per row under its headings."""
    if not tabular(question.kind):
        return question.answer or ''
    try:
        rows = json.loads(question.answer or '[]')
    except ValueError:
        return question.answer or ''
    lines = [' | '.join(question.columns)] if question.columns else []
    lines += [' | '.join(str(cell) for cell in row) for row in rows if isinstance(row, list) and any(str(c).strip() for c in row)]
    return '\n'.join(lines)
