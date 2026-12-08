"""Seller Interview Word round trip in the two-column workbook format used by the newer examples:
numbered sections, each a table of "Question / Diligence Topic | Seller Response"."""
import io
import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

HEADER_LEFT = 'Question / Diligence Topic'
HEADER_RIGHT = 'Seller Response'
NAVY = RGBColor(0x14, 0x2B, 0x4C)
SECTION_RE = re.compile(r'^\s*\d+\.\s+(.*)$')
# "N/A", "N/A - reason", "n/a: reason", "Not applicable – reason" in a Seller Response cell.
NA_RE = re.compile(r'^\s*(?:n/?a|not\s+applicable)(?![\w/])\s*[-–—:.,]?\s*(.*)$', re.IGNORECASE | re.DOTALL)


def _shade(cell, hex_fill):
    properties = cell._tc.get_or_add_tcPr()
    shading = OxmlElement('w:shd')
    shading.set(qn('w:val'), 'clear')
    shading.set(qn('w:color'), 'auto')
    shading.set(qn('w:fill'), hex_fill)
    properties.append(shading)


def export_interview(interview):
    """Return .docx bytes for an interview (questions ordered as stored)."""
    deal = interview.deal
    document = Document()
    style = document.styles['Normal']
    style.font.name = 'Calibri'
    style.font.size = Pt(10.5)

    title = document.add_paragraph()
    run = title.add_run(f'{deal.organization.name}® Seller Interview Workbook')
    run.bold, run.font.size, run.font.color.rgb = True, Pt(20), NAVY
    subtitle = document.add_paragraph()
    subtitle.add_run(f'{deal.company_name} · Confidential').italic = True
    document.add_paragraph(
        'Please review every prepopulated answer, correct anything inaccurate, and complete the open questions. '
        'Mark a question "N/A" if it does not apply.'
    )

    sections = []
    for question in interview.questions.all():
        if not sections or sections[-1][0] != question.section_title:
            sections.append((question.section_title, []))
        sections[-1][1].append(question)

    for number, (section, questions) in enumerate(sections, start=1):
        heading = document.add_paragraph()
        heading_run = heading.add_run(f'{number}. {section}')
        heading_run.bold, heading_run.font.size, heading_run.font.color.rgb = True, Pt(13), NAVY
        table = document.add_table(rows=1, cols=2)
        table.style = 'Table Grid'
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for cell, label in zip(table.rows[0].cells, (HEADER_LEFT, HEADER_RIGHT)):
            cell.text = ''
            header_run = cell.paragraphs[0].add_run(label)
            header_run.bold = True
            header_run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            _shade(cell, '142B4C')
        for question in questions:
            left, right = table.add_row().cells
            left.text = ('Note: ' if question.kind == 'note' else '') + question.prompt + ('' if question.is_required or question.kind == 'note' else ' (optional)')
            if question.answer_state == 'not_applicable':
                right.text = 'N/A' + (f' - {question.na_reason}' if question.na_reason else '')
            else:
                right.text = answer_text(question)
        document.add_paragraph()

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def import_interview(data):
    """Parse a workbook back into [{'section','text','answer','required','notApplicable','naReason'}].

    An N/A cell gives an empty answer plus notApplicable/naReason. Raises ValueError if no rows are found."""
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
            for row in child.iter(qn('w:tr')):
                cells = [
                    '\n'.join(''.join(t.text or '' for t in p.iter(qn('w:t'))) for p in cell.iter(qn('w:p'))).strip()
                    for cell in row.iter(qn('w:tc'))
                ]
                if len(cells) < 2 or not cells[0] or cells[0] == HEADER_LEFT:
                    continue
                prompt, answer = cells[0], cells[1]
                required = not prompt.endswith(' (optional)')
                prompt = prompt.removesuffix(' (optional)')
                na = NA_RE.match(answer)
                items.append({'section': section, 'text': prompt, 'answer': '' if na else answer, 'required': required,
                              'notApplicable': bool(na), 'naReason': na.group(1).strip() if na else ''})
    if not items:
        raise ValueError('No interview questions were found. Use the two-column workbook format from "Download Word".')
    return items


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
