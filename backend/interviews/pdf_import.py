"""A completed Seller Interview workbook uploaded as a PDF (the Word workbook saved or printed to PDF).

The PDF keeps the workbook's question tables: a header row "Question / Diligence Topic | Seller Response" (repeated on
every page and after every block), then one row per question with its number ("1.2") in the left column and the
seller's answer in the right one. The reader finds the response column from that header, reads each row's question
and answer, and returns the same rows as the Word importer (docx_io.import_interview), so they are matched to the
interview's questions in the same way (docx_io.match_rows: by section and question text).

A PDF cannot carry the workbook's structure back: tables, charts and pictures between the question tables are skipped,
and only answers are read. A scan (no text) or a PDF that is not the workbook raises ValueError with a plain message.
"""
import re

from .docx_io import CAPTION_RE, CONTENT_LABELS, HEADER_LEFT, HEADER_RIGHT, SUGGESTED_LABEL, TITLE, _item

NUMBER_RE = re.compile(r'^\d+\.\d+$')  # "1.2" before each question
SECTION_RE = re.compile(r'^\d+\.$')  # "2." of "2. Operations"
LINE_TOLERANCE = 2.5  # points: words whose middles are this close sit on one line
COLUMN_SLACK = 3  # points: the answer text starts at the response column's left edge (cell padding included)
LETTERS = re.compile(r'[^A-Z]')

SCAN = 'This PDF has no readable text (it may be a scan). Upload the Word file instead, or type the answers.'
NOT_WORKBOOK = ('No interview questions were found in this PDF. Upload the Word file you downloaded, or a PDF saved '
                'from it, or type the answers.')


def _lines(page):
    """The page's words grouped into lines, top to bottom: [[(x0, x1, text), ...], ...] sorted left to right."""
    words = sorted(page.get_text('words'), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines, middle = [], None
    for x0, y0, x1, y1, text, *_ in words:
        centre = (y0 + y1) / 2
        if middle is None or abs(centre - middle) > LINE_TOLERANCE:
            lines.append([])
            middle = centre
        lines[-1].append((x0, x1, text))
    return [sorted(line) for line in lines]


def _response_column(line):
    """The x where "Seller Response" starts on a header line, else None."""
    texts = [w[2] for w in line]
    joined = ' '.join(texts)
    if HEADER_LEFT not in joined or HEADER_RIGHT not in joined:
        return None
    first = HEADER_RIGHT.split()[0]
    for index, word in enumerate(line):
        if word[2] == first and ' '.join(texts[index:index + len(HEADER_RIGHT.split())]) == HEADER_RIGHT:
            return word[0]
    return None


class _Row:
    def __init__(self, section, words):
        self.section, self.question, self.answer = section, [w[2] for w in words], []

    def add(self, left, right):
        self.question += [w[2] for w in left]
        if right:
            self.answer.append(' '.join(w[2] for w in right))

    def item(self):
        prompt = ' '.join(self.question).strip()
        kind = next((k for k, label in CONTENT_LABELS.items() if prompt.startswith(label) or prompt == label.strip()),
                    'question')
        required = not prompt.endswith('(optional)')
        label = CONTENT_LABELS.get(kind, '')
        prompt = '' if prompt == label.strip() else prompt.removeprefix(label).removesuffix('(optional)').strip()
        lines = self.answer
        # Compared on its letters: a PDF may draw the label's dash as another character.
        if lines and LETTERS.sub('', lines[0].upper()) == LETTERS.sub('', SUGGESTED_LABEL):
            answer = SUGGESTED_LABEL + '\n' + ' '.join(lines[1:])
        else:
            answer = ' '.join(lines)
        return _item(self.section, prompt, answer.strip(), kind, required, [], 0)


def import_interview_pdf(data):
    """Rows as docx_io.import_interview gives them, read from a PDF of the workbook. Raises ValueError."""
    import pymupdf

    try:
        document = pymupdf.open(stream=data, filetype='pdf')
    except Exception as exc:  # pymupdf raises several types for a damaged or non-PDF file
        raise ValueError('The file is not a readable PDF') from exc
    if document.needs_pass:
        raise ValueError('The PDF is password-protected. Upload a copy without a password, or the Word file.')
    rows, section, column, in_table, current, any_text = [], 'Company questionnaire', None, False, None, False

    def close():
        nonlocal current
        if current is not None:
            rows.append(current.item())
        current = None

    with document:
        for page in document:
            for line in _lines(page):
                any_text = True
                text = ' '.join(w[2] for w in line)
                if TITLE in text and '|' in text:
                    continue  # the running footer: "{mark} | Seller Interview Workbook | {company}"
                header = _response_column(line)
                if header is not None:  # repeated on every page: a row split across pages goes on
                    column, in_table = header, True
                    continue
                # A section heading starts at the left margin; "1. Restaurants" in an answer sits in the response column.
                if SECTION_RE.match(line[0][2]) and len(line) > 1 and (column is None or line[0][0] < column - COLUMN_SLACK):
                    close()
                    section, in_table = ' '.join(w[2] for w in line[1:])[:200], False
                    continue
                if CAPTION_RE.match(text):
                    close()
                    in_table = False  # a table, chart or picture block: skipped until the next question table
                    continue
                if not in_table or column is None:
                    continue
                if any(w[0] < column - COLUMN_SLACK and w[1] > column + COLUMN_SLACK for w in line):
                    close()
                    in_table = False  # text across both columns: a note between the tables
                    continue
                left = [w for w in line if w[0] < column - COLUMN_SLACK]
                right = [w for w in line if w[0] >= column - COLUMN_SLACK]
                if left and NUMBER_RE.match(left[0][2]):
                    close()
                    current = _Row(section, left[1:])
                    current.add([], right)
                elif current is not None:
                    current.add(left, right)
        close()
    if not any_text:
        raise ValueError(SCAN)
    rows = [row for row in rows if row['text']]
    if not rows:
        raise ValueError(NOT_WORKBOOK)
    return rows
