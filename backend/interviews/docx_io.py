"""Seller Interview Word round trip in the layout of the client's sample workbooks ("Seller Interview - Direct
Peptides", "Ambridge Rose Seller Interview", "Rapid Radios Seller Interview"):

- a cover page: a dark band with the brand, "Confidential transaction materials", the company and the title; who the
  workbook is prepared for and by; how to complete it;
- a contents page that links to each section and gives its number of questions;
- numbered sections ("1. General Information"), each a table of "Question / Diligence Topic | Seller Response" whose
  header row, in the brand colour, repeats on every page, with numbered questions ("1.1");
- after the cover, a running header (brand, Confidential) and footer (company, document, version, Page X of Y).

Calibri throughout (the samples' theme font, installed with every Office version), Cambria for the company name on
the cover. Suggested answers carry a SUGGESTED_LABEL line; the importer removes it again, and the question numbers."""
import io
import re
from datetime import date

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Emu, Inches, Pt, RGBColor, Twips

from .services import INDUSTRY_SECTION, TAILORED_SECTION

HEADER_LEFT = 'Question / Diligence Topic'
HEADER_RIGHT = 'Seller Response'
SUGGESTED_LABEL = 'SUGGESTED — PLEASE CONFIRM'
SECTION_RE = re.compile(r'^\s*\d+\.\s+(.*)$')
QUESTION_NUMBER_RE = re.compile(r'^\d+\.\d+\t')  # "1.2<tab>" before each question in the exported workbook
# "N/A", "N/A - reason", "n/a: reason", "Not applicable – reason" in a Seller Response cell.
NA_RE = re.compile(r'^\s*(?:n/?a|not\s+applicable)(?![\w/])\s*[-–—:.,]?\s*(.*)$', re.IGNORECASE | re.DOTALL)

FONT, DISPLAY_FONT = 'Calibri', 'Cambria'
INK = '222222'
GREY = '5F6B76'
DEFAULT_PRIMARY = '1F4E79'
COVER_FILL = '102433'  # the dark band of the samples' cover
COVER_SOFT = 'C9D6E3'
ACCENT = 'B4532A'  # terracotta, on white
ACCENT_ON_DARK = 'F2A779'  # terracotta, on the cover band
RESPONSE_FILL = 'F7F9FB'
CALLOUT_FILL = 'F3F6FA'
BORDER = 'D4DEE8'
LABEL_COLOR = '9A5B13'
TEXT_WIDTH = 10080  # twips: 7.0" between 0.75" margins
QUESTION_WIDTH, RESPONSE_WIDTH = 5616, 4464  # 3.9" | 3.1": the question column wider, as in the samples
CELL_PAD = 120  # twips of padding inside a table cell
NUMBER_INDENT = Inches(0.42)  # room for "10.12" before a question
# The instructions box: its left rule (eighths of a point), side rules and their distance from the text (points).
BOX_RULE, BOX_SIDE, BOX_SPACE = 24, 6, 10
SECTION_INTROS = {TAILORED_SECTION: 'Questions prepared for {company} in particular.',
                  INDUSTRY_SECTION: 'Questions about the industry and market the business operates in.'}
# Run properties that come after w:spacing (OOXML order), for inserting letter spacing.
AFTER_SPACING = ('w:w', 'w:kern', 'w:position', 'w:sz', 'w:szCs', 'w:highlight', 'w:u', 'w:effect', 'w:bdr', 'w:shd',
                 'w:fitText', 'w:vertAlign', 'w:rtl', 'w:cs', 'w:em', 'w:lang', 'w:eastAsianLayout', 'w:specVanish')
# Brands whose name is a registered mark; others use listing_rules['brand_mark'] or their plain name.
REGISTERED_BRANDS = {'Website Closers', 'SellerForce'}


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
    """What the cover says, from one place for the Word file and the editor and seller pages: brand mark and colour,
    the band's subtitle, the details lines, how to complete the workbook and the confidentiality note."""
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
    """The workbook's design for the editor and seller pages (JSON): the Word file's cover, colours and section
    introductions, so the pages on screen look like the file."""
    book = workbook_details(interview)
    return {**book, 'primary': f"#{book['primary']}", 'onPrimary': f"#{text_on(book['primary'])}",
            'details': [{'label': label, 'value': value} for label, value in book['details']],
            'intros': {title: intro.format(company=book['company']) for title, intro in SECTION_INTROS.items()}}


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


def _margins(cell, top=CELL_PAD, left=CELL_PAD, bottom=CELL_PAD, right=CELL_PAD):
    margins = _element('w:tcMar')
    for side, value in (('top', top), ('left', left), ('bottom', bottom), ('right', right)):
        margins.append(_element(f'w:{side}', w=value, type='dxa'))
    _replace(cell._tc.get_or_add_tcPr(), margins, ('w:textDirection', 'w:tcFitText', 'w:vAlign', 'w:hideMark'))


def _paragraph_box(paragraph, fill=None, left=None, top=None, pad=None):
    """Paragraph shading and borders, placed where OOXML expects them inside w:pPr. Consecutive paragraphs with the
    same box form one box; `pad` adds space (points) above and below the box, in its fill colour. Word draws the
    side borders outside the text (BOX_SPACE plus their width): indent the text by that to keep the box inside the
    margins."""
    properties = paragraph._p.get_or_add_pPr()
    later = ('w:shd', 'w:tabs', 'w:suppressAutoHyphens', 'w:spacing', 'w:ind', 'w:contextualSpacing', 'w:jc', 'w:rPr')
    if left or top or pad:
        borders = _element('w:pBdr')
        if top or pad:
            borders.append(_element('w:top', val='single', sz=6, space=pad or 6, color=top or fill))
        if left:
            borders.append(_element('w:left', val='single', sz=BOX_RULE, space=BOX_SPACE, color=left))
        if pad:
            borders.append(_element('w:bottom', val='single', sz=6, space=pad, color=fill))
            borders.append(_element('w:right', val='single', sz=BOX_SIDE, space=BOX_SPACE, color=fill))
        _insert(properties, borders, later)
    if fill:
        _insert(properties, _element('w:shd', val='clear', color='auto', fill=fill), later[1:])


def _styles(document, primary):
    styles = document.styles
    normal = styles['Normal']
    normal.font.name, normal.font.size, normal.font.color.rgb = FONT, Pt(10), RGBColor.from_string(INK)
    fonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
    fonts.set(qn('w:eastAsia'), FONT)
    fonts.set(qn('w:cs'), FONT)
    normal.paragraph_format.space_after = Pt(4)
    normal.paragraph_format.line_spacing = 1.1

    def add(name, size, color=INK, bold=False, italic=False, after=3, before=0):
        style = styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = normal
        style.font.size, style.font.color.rgb = Pt(size), RGBColor.from_string(color)
        style.font.bold, style.font.italic = bold, italic
        style.paragraph_format.space_after, style.paragraph_format.space_before = Pt(after), Pt(before)
        return style

    add('Workbook Small', 8.5, GREY)
    add('Workbook Detail', 10, INK, after=2)
    add('Workbook Eyebrow', 8, ACCENT, bold=True, after=2)
    add('Workbook Title', 24, primary, bold=True, after=4)
    add('Workbook Contents', 11, INK, after=0).paragraph_format.line_spacing = 1.6
    add('Workbook Section', 15, primary, bold=True, after=6, before=22).paragraph_format.keep_with_next = True
    add('Workbook Intro', 9.5, GREY, italic=True, after=6).paragraph_format.keep_with_next = True
    add('Workbook Table Head', 9, text_on(primary), bold=True, after=0)
    add('Workbook Question', 10, INK, after=0)
    add('Workbook Answer', 10, INK, after=0)
    add('Workbook Label', 7.5, LABEL_COLOR, bold=True, after=1)
    add('Workbook Callout', 9.5, INK, after=0)


def _run(paragraph, text, size=None, color=None, bold=None, italic=None, font=None):
    run = paragraph.add_run(text)
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    if font:
        run.font.name = font
    run.bold, run.italic = bold, italic
    return run


def _caps(paragraph, text, size, color, bold=True, spacing=24):
    """Shown in capitals with letter spacing (in twentieths of a point), like the samples' small labels; the text
    itself keeps its case."""
    run = _run(paragraph, text, size, color, bold)
    run.font.all_caps = True
    _insert(run._r.get_or_add_rPr(), _element('w:spacing', val=spacing), AFTER_SPACING)
    return run


def _right_tab(paragraph, leader=None):
    paragraph.paragraph_format.tab_stops.add_tab_stop(Twips(TEXT_WIDTH), WD_TAB_ALIGNMENT.RIGHT,
                                                      leader or WD_TAB_LEADER.SPACES)


def _field(paragraph, instruction, placeholder, size=8, color=GREY):
    """A PAGE / NUMPAGES field that Word and LibreOffice update when the document is opened or printed."""
    for part in ('begin', 'instr', 'separate', 'text', 'end'):
        run = _run(paragraph, placeholder if part == 'text' else '', size, color)
        if part == 'instr':
            code = OxmlElement('w:instrText')
            code.set(qn('xml:space'), 'preserve')
            code.text = f' {instruction} '
            run._r.append(code)
        elif part != 'text':
            run._r.append(_element('w:fldChar', fldCharType=part))


def _bookmark(paragraph, name, number):
    """A bookmark around the paragraph, for the contents' links."""
    start = _element('w:bookmarkStart', id=number, name=name)
    properties = paragraph._p.pPr
    if properties is not None:
        properties.addnext(start)
    else:
        paragraph._p.insert(0, start)
    paragraph._p.append(_element('w:bookmarkEnd', id=number))


def _link(paragraph, text, anchor, size=11, color=INK):
    """A link to a bookmark in this document (the section a contents line names)."""
    link = _element('w:hyperlink', anchor=anchor, history=1)
    run = OxmlElement('w:r')
    properties = OxmlElement('w:rPr')
    properties.append(_element('w:color', val=color))
    properties.append(_element('w:sz', val=int(size * 2)))
    run.append(properties)
    content = OxmlElement('w:t')
    content.set(qn('xml:space'), 'preserve')
    content.text = text
    run.append(content)
    link.append(run)
    paragraph._p.append(link)


def _page_setup(document, interview, mark, primary):
    section = document.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.top_margin, section.bottom_margin = Inches(0.8), Inches(0.75)
    section.left_margin = section.right_margin = Inches(0.75)
    section.header_distance = section.footer_distance = Inches(0.35)
    section.different_first_page_header_footer = True  # the cover has neither
    section.first_page_header.is_linked_to_previous = False
    section.first_page_footer.is_linked_to_previous = False
    header = section.header.paragraphs[0]
    header.style = document.styles['Normal']  # the built-in Header and Footer styles bring their own tab stops
    _right_tab(header)
    _caps(header, mark, 7.5, primary)
    header.add_run('\t')
    _caps(header, 'Confidential', 7.5, GREY)
    footer = section.footer.paragraphs[0]
    footer.style = document.styles['Normal']
    _paragraph_box(footer, top=BORDER)
    _right_tab(footer)
    _caps(footer, f'{interview.deal.company_name}  /  Seller Interview Workbook  /  Version {interview.version}', 7,
          GREY, spacing=16)
    footer.add_run('\t')
    _run(footer, 'Page ', 8, GREY)
    _field(footer, 'PAGE', '1')
    _run(footer, ' of ', 8, GREY)
    _field(footer, 'NUMPAGES', '1')


def _frame(table, width, borders=None, padding=CELL_PAD):
    """A fixed-width table at the full text width: borders in `borders` colour, or none. Word (in the Word 2010
    compatibility mode python-docx writes) draws a table's left border its first cell's left `padding` before the
    margin: the table is indented by that, so it lines up with the text above it."""
    table.autofit = False
    properties = table._tbl.tblPr
    size = properties.find(qn('w:tblW'))
    if size is not None:
        size.set(qn('w:w'), str(width))
        size.set(qn('w:type'), 'dxa')
    if padding:
        _insert(properties, _element('w:tblInd', w=padding, type='dxa'),
                ('w:tblBorders', 'w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook'))
    lines = _element('w:tblBorders')
    for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        lines.append(_element(f'w:{side}', val='single', sz=4, space=0, color=borders) if borders
                     else _element(f'w:{side}', val='nil'))
    _insert(properties, lines, ('w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook'))  # autofit off: fixed layout


def _cover(document, book):
    """Page 1: the dark band (brand, Confidential, company, title), the workbook's details and how to complete it
    (`book`: workbook_details)."""
    mark, primary = book['mark'], book['primary']
    band = document.add_table(rows=1, cols=1)
    _frame(band, TEXT_WIDTH, padding=0)
    band.rows[0].height, band.rows[0].height_rule = Inches(3.5), WD_ROW_HEIGHT_RULE.AT_LEAST
    cell = _cell(band.cell(0, 0), TEXT_WIDTH, COVER_FILL)
    # No side padding in the cell, so the band lies on the margins: the text is indented instead.
    _margins(cell, top=620, left=0, bottom=560, right=0)
    brand = cell.paragraphs[0]
    _caps(brand, mark, 10, 'FFFFFF')
    brand.paragraph_format.space_after = Pt(58)
    eyebrow = cell.add_paragraph()
    _caps(eyebrow, 'Confidential transaction materials', 8, ACCENT_ON_DARK)
    eyebrow.paragraph_format.space_after = Pt(8)
    company = cell.add_paragraph()
    _run(company, book['company'], 22, COVER_SOFT, font=DISPLAY_FONT)
    company.paragraph_format.space_after = Pt(0)
    title = cell.add_paragraph()
    _run(title, 'Seller Interview Workbook', 30, 'FFFFFF', bold=True)
    title.paragraph_format.space_after = Pt(6)
    subtitle = cell.add_paragraph()
    _run(subtitle, book['subtitle'], 11, COVER_SOFT)
    for paragraph in cell.paragraphs:
        paragraph.paragraph_format.left_indent = paragraph.paragraph_format.right_indent = Twips(620)

    details = book['details']
    for number, (label, value) in enumerate(details):
        line = document.add_paragraph(style='Workbook Detail')
        line.paragraph_format.tab_stops.add_tab_stop(Inches(1.45))
        if number == 0:
            line.paragraph_format.space_before = Pt(26)
        if number == len(details) - 1:
            line.paragraph_format.space_after = Pt(26)
        _caps(line, label, 7.5, GREY, spacing=16)
        line.add_run('\t')
        _run(line, value)

    steps = book['steps']
    # The box's side borders are drawn outside the text: inset the text by them, so the box lies on the margins.
    inset, right = Emu(Pt(BOX_SPACE + BOX_RULE / 8)), Emu(Pt(BOX_SPACE + BOX_SIDE / 8))
    heading = document.add_paragraph(style='Workbook Callout')
    heading.paragraph_format.left_indent, heading.paragraph_format.right_indent = inset, right
    _run(heading, 'How to complete this workbook', 11, primary, bold=True)
    for number, step in enumerate(steps, start=1):
        line = document.add_paragraph(style='Workbook Callout')
        form, hang = line.paragraph_format, Inches(0.3)  # the step's number hangs to the left of its text
        form.left_indent, form.first_line_indent, form.right_indent = Emu(inset + hang), -hang, right
        form.tab_stops.add_tab_stop(Emu(inset + hang))
        form.space_before = Pt(4)
        _run(line, str(number), color=ACCENT, bold=True)
        line.add_run('\t' + step)
    for line in [heading] + document.paragraphs[-len(steps):]:
        _paragraph_box(line, fill=CALLOUT_FILL, left=primary, pad=8)
    note = document.add_paragraph(style='Workbook Small')
    note.paragraph_format.space_before = Pt(18)
    note.add_run(book['note'])


def _sections(interview):
    sections = []
    for question in interview.questions.all():
        if not sections or sections[-1][0] != question.section_title:
            sections.append((question.section_title, []))
        sections[-1][1].append(question)
    return sections


def _contents(document, interview, sections):
    """Page 2: every section, with a link to it and its number of questions."""
    eyebrow = document.add_paragraph(style='Workbook Eyebrow')
    eyebrow.paragraph_format.page_break_before = True
    _caps(eyebrow, interview.deal.company_name, 8, ACCENT)
    document.add_paragraph('Contents', style='Workbook Title')
    total = sum(1 for _, questions in sections for q in questions if q.kind != 'note')
    intro = document.add_paragraph(style='Workbook Small')
    intro.paragraph_format.space_after = Pt(14)
    intro.add_run(f'{len(sections)} sections · {total} questions. Select a section to go to it.')
    for number, (title, questions) in enumerate(sections, start=1):
        count = sum(1 for q in questions if q.kind != 'note')
        line = document.add_paragraph(style='Workbook Contents')
        line.paragraph_format.tab_stops.add_tab_stop(Inches(0.5))
        _right_tab(line, WD_TAB_LEADER.DOTS)
        _run(line, f'{number:02d}', 10, ACCENT, bold=True)
        line.add_run('\t')
        _link(line, title, f'section_{number}')
        line.add_run('\t')
        _run(line, f"{count} question{'s' if count != 1 else ''}", 9.5, GREY)


def _cell(cell, width, fill, bottom=120):
    cell.width = Twips(width)
    if fill:
        _shade(cell, fill)
    _margins(cell, bottom=bottom)
    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
    return cell


def _table(document, primary):
    table = document.add_table(rows=1, cols=2)
    _frame(table, QUESTION_WIDTH + RESPONSE_WIDTH, borders=BORDER)
    for column, value in zip(table.columns, (QUESTION_WIDTH, RESPONSE_WIDTH)):
        column.width = Twips(value)
    header = table.rows[0]
    header.height, header.height_rule = Twips(380), WD_ROW_HEIGHT_RULE.AT_LEAST
    header._tr.get_or_add_trPr().append(_element('w:tblHeader'))  # repeated at the top of every page
    for cell, width, label in zip(header.cells, (QUESTION_WIDTH, RESPONSE_WIDTH), (HEADER_LEFT, HEADER_RIGHT)):
        _cell(cell, width, primary, bottom=100)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        paragraph = cell.paragraphs[0]
        paragraph.style = 'Workbook Table Head'
        _run(paragraph, label, color=text_on(primary))
    return table


def _question_row(table, question, number, primary):
    row = table.add_row()
    row.height, row.height_rule = Inches(0.55), WD_ROW_HEIGHT_RULE.AT_LEAST
    row._tr.get_or_add_trPr().insert(0, _element('w:cantSplit'))  # a row never breaks across pages
    left = _cell(row.cells[0], QUESTION_WIDTH, None, bottom=170)
    right = _cell(row.cells[1], RESPONSE_WIDTH, RESPONSE_FILL, bottom=170)
    prompt = left.paragraphs[0]
    prompt.style = 'Workbook Question'
    if question.kind == 'note':
        _run(prompt, 'Note: ', color=GREY, bold=True)
        _run(prompt, question.prompt, color=GREY, italic=True)
    else:
        prompt.paragraph_format.left_indent, prompt.paragraph_format.first_line_indent = NUMBER_INDENT, -NUMBER_INDENT
        prompt.paragraph_format.tab_stops.add_tab_stop(NUMBER_INDENT)
        _run(prompt, number, 9.5, primary, bold=True)
        prompt.add_run('\t')
        _run(prompt, question.prompt)
        if not question.is_required:
            _run(prompt, ' (optional)', 8.5, GREY)
    response = right.paragraphs[0]
    response.style = 'Workbook Answer'
    if question.kind == 'note':
        return
    if question.answer_state == 'not_applicable':
        _run(response, 'N/A' + (f' - {question.na_reason}' if question.na_reason else ''))
        return
    text = answer_text(question)
    if text and is_suggestion(question):
        response.style = 'Workbook Label'
        response.add_run(SUGGESTED_LABEL)
        _run(right.add_paragraph(style='Workbook Answer'), text, italic=True)
    elif text:
        _run(response, text)


def export_interview(interview):
    """Return .docx bytes for an interview (questions ordered as stored)."""
    deal, book = interview.deal, workbook_details(interview)
    mark, primary = book['mark'], book['primary']
    document = Document()
    _styles(document, primary)
    _page_setup(document, interview, mark, primary)
    _cover(document, book)
    sections = _sections(interview)
    _contents(document, interview, sections)
    for number, (title, questions) in enumerate(sections, start=1):
        heading = document.add_paragraph(style='Workbook Section')
        if number == 1:  # starts the page after the contents, where Word would keep the space above it
            heading.paragraph_format.page_break_before, heading.paragraph_format.space_before = True, Pt(0)
        _run(heading, f'{number}.', color=ACCENT)
        _run(heading, f' {title}')
        _bookmark(heading, f'section_{number}', number)
        intro = SECTION_INTROS.get(title)
        if intro:
            document.add_paragraph(intro.format(company=deal.company_name), style='Workbook Intro')
        table = _table(document, primary)
        asked = 0
        for question in questions:
            if question.kind != 'note':
                asked += 1
            _question_row(table, question, f'{number}.{asked}', primary)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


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


def import_interview(data):
    """Parse a workbook back into [{'section','text','answer','required','kind','notApplicable','naReason'}].

    Only tables whose first row is the "Question / Diligence Topic | Seller Response" header are read (current
    and older layouts both have it), so a table pasted elsewhere is ignored. A "Note: ..." row is a note (kind
    'note'); the suggestion label is removed; an N/A cell gives an empty answer plus notApplicable/naReason.
    Raises ValueError if no rows are found."""
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several types for non-docx input
        raise ValueError('The file is not a readable Word (.docx) document') from exc

    items = []
    section = 'Company questionnaire'
    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            text = ''.join(node.text or '' for node in child.iter(qn('w:t'))).strip()
            match = SECTION_RE.match(text)
            if match:
                section = match.group(1).strip()[:200]
        elif tag == 'tbl':
            rows = child.findall(qn('w:tr'))
            if not rows or (_cells(rows[0]) or [''])[0] != HEADER_LEFT:
                continue
            for row in rows[1:]:
                cells = _cells(row)
                if len(cells) < 2 or not cells[0]:
                    continue
                prompt, (answer, suggested) = QUESTION_NUMBER_RE.sub('', cells[0], count=1), _without_label(cells[1])
                kind = 'note' if prompt.startswith('Note: ') else 'question'
                required = not prompt.endswith(' (optional)')
                prompt = prompt.removeprefix('Note: ').removesuffix(' (optional)')
                na = NA_RE.match(answer)
                items.append({'section': section, 'text': prompt, 'answer': '' if na else answer, 'required': required,
                              'kind': kind, 'notApplicable': bool(na), 'naReason': na.group(1).strip() if na else '',
                              'suggested': suggested})
    if not items:
        raise ValueError('No interview questions were found. Use the two-column workbook format from "Download Word".')
    return items


def norm_text(text):
    return ' '.join(str(text or '').lower().split())


def match_rows(questions, rows):
    """Pair imported rows with questions: by section and text, else by text when only one question has it, else
    by position when the lists line up. Returns [(row, question or None)]; a question is paired at most once."""
    by_key, by_text = {}, {}
    for question in questions:
        by_key.setdefault((norm_text(question.section_title), norm_text(question.prompt)), question)
        by_text.setdefault(norm_text(question.prompt), []).append(question)
    same_order = len(rows) == len(questions)
    pairs, used = [], set()
    for index, row in enumerate(rows):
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
    """A table cell comes back as "a | b" lines (see answer_text); store it as JSON rows again."""
    import json

    rows = [[cell.strip() for cell in line.split('|')] for line in text.splitlines() if line.strip()]
    if rows and question.columns and [norm_text(c) for c in rows[0]] == [norm_text(c) for c in question.columns]:
        rows = rows[1:]
    width = max(len(question.columns or []), 1)
    rows = [(row + [''] * width)[:width] for row in rows if any(row)]
    return json.dumps(rows) if rows else ''


def cell_answer(question, text):
    """The stored answer for a Seller Response cell: the current answer when the cell still shows it unchanged
    (so its state and source stay), a table's rows as JSON again, otherwise the cell text."""
    text = text.strip()
    if text == answer_text(question).strip():
        return question.answer or ''
    return table_answer(question, text) if question.kind == 'table' else text


def answer_text(question):
    """Plain text for the Word cell. A table answer (JSON rows) becomes one line per row under its headings."""
    if question.kind != 'table':
        return question.answer or ''
    import json

    try:
        rows = json.loads(question.answer or '[]')
    except ValueError:
        return question.answer or ''
    lines = [' | '.join(question.columns)] if question.columns else []
    lines += [' | '.join(str(cell) for cell in row) for row in rows if isinstance(row, list) and any(str(c).strip() for c in row)]
    return '\n'.join(lines)
