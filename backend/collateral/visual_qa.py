"""Checks of a rendered CIM a careful banker would make by eye (D88), done by code on the PDF and the PowerPoint: small
type, sparse pages, missing pictures and charts, page numbers, repeated sentences, missing notes under figures, text that
is in the PowerPoint but not in the PDF, and prose that contradicts the approved financials."""
import io
import re
from decimal import Decimal

POINTS = 72
TOP, BOTTOM, FOOTER = 1.5, 6.78, 6.9  # inches: the content area and where the footer starts
MIN_BODY_SIZE = 7.9
NEARLY_EMPTY, SPARSE = 0.35, 0.55  # how far down the content area a page's content must reach
REPEATED_WORDS = 12
SENTENCE = re.compile(r'(?<=[.!?])\s+|:\s+|\n+')  # a card's title is not part of its sentence


def _finding(severity, check, page, message, fix='', **extra):
    return {'severity': severity, 'check': check, 'page': page, 'message': message, 'fix': fix, **extra}


def _reach(pdf_page, info):
    """The share of the content area's height the page's content reaches down to: from the elements planned (their boxes
    are often taller than their text) limited to what is drawn there."""
    bottom = 0.0
    for block in pdf_page.get_text('dict')['blocks']:
        x0, y0, x1, y1 = block['bbox']
        if y1 <= TOP * POINTS or y0 >= BOTTOM * POINTS:
            continue
        if block.get('type') == 0:
            sizes = [s['size'] for line in block['lines'] for s in line['spans'] if s['text'].strip()]
            if not sizes or max(sizes) < 9:  # a note under the figures is not content
                continue
        bottom = max(bottom, min(y1, BOTTOM * POINTS))
    for element in info.get('elements') or []:
        if element['role'] in ('chart', 'picture', 'table', 'stat', 'tile', 'takeaway', 'sidebar'):
            bottom = max(bottom, min(element['y'] + element['h'], BOTTOM) * POINTS)
    return max(0.0, (bottom / POINTS - TOP) / (BOTTOM - TOP))


def _covered(rect, boxes):
    """The largest share of `rect` (inches) covered by one of `boxes` (points)."""
    x, y, w, h = (v * POINTS for v in rect)
    best = 0.0
    for x0, y0, x1, y1 in boxes:
        width, height = min(x + w, x1) - max(x, x0), min(y + h, y1) - max(y, y0)
        if width > 0 and height > 0:
            best = max(best, width * height / (w * h))
    return best


def page_checks(pdf_page, index, info, page, financial, last_appendix=False):
    """[finding] for one rendered slide. `info` is the plan's slide (editor.slide_info), `page` the CIM page on it."""
    number, findings = info.get('page'), []
    where = f"Page {number} ({page.get('title') or 'untitled'})" if number else info.get('label') or f'Slide {index + 1}'
    if info.get('kind') in ('cover', 'divider'):
        return findings
    blocks = pdf_page.get_text('dict')['blocks']
    spans = [(s['size'], s['text'].strip(), line['bbox']) for block in blocks if block.get('type') == 0
             for line in block['lines'] for s in line['spans'] if s['text'].strip()]
    tiny = [text for size, text, box in spans if size < MIN_BODY_SIZE and box[1] < FOOTER * POINTS and len(text) > 2]
    if tiny:
        findings.append(_finding('major', 'visual', number, f'{where}: text is too small to read ("{tiny[0][:50]}").',
                                 fix='Shorten the page so its text can be larger.'))
    pictures = [e for e in info.get('elements') or [] if e['role'] == 'picture']
    drawn = [i['bbox'] for i in pdf_page.get_image_info()]
    if any(_covered((e['x'], e['y'], e['w'], e['h']), drawn) < 0.5 for e in pictures):
        findings.append(_finding('critical', 'visual', number, f'{where}: its picture is missing from the rendered slide. '
                                                                'Replace the picture, or save the pages again.'))
    charts = [e for e in info.get('elements') or [] if e['role'] == 'chart']
    if charts:
        shapes = [d['rect'] for d in pdf_page.get_drawings()]
        for e in charts:
            box = (e['x'] * POINTS, e['y'] * POINTS, (e['x'] + e['w']) * POINTS, (e['y'] + e['h']) * POINTS)
            inside = [r for r in shapes if r.x0 >= box[0] - 2 and r.y0 >= box[1] - 2 and r.x1 <= box[2] + 2 and r.y1 <= box[3] + 2
                      and max(r.width, r.height) > 3]
            if not inside and _covered((e['x'], e['y'], e['w'], e['h']), drawn) < 0.3:
                findings.append(_finding('critical', 'visual', number, f'{where}: a chart is missing from the rendered slide. '
                                                                        'Save the pages again to draw it.'))
                break
    footer = [text for _size, text, box in spans if box[1] >= FOOTER * POINTS]
    if str(index + 1) not in footer:
        findings.append(_finding('major', 'visual', number, f'{where}: the page number is missing or wrong '
                                                            f'(expected {index + 1}).'))
    if number and not last_appendix:
        reach = _reach(pdf_page, info)
        if reach < NEARLY_EMPTY:
            findings.append(_finding('major', 'visual', number, f'{where} is nearly empty: its content ends {reach:.0%} of the way '
                                                                'down the page. Add facts to this topic in the interview or on '
                                                                'the page, or merge it with the page next to it.'))
        elif reach < SPARSE:
            findings.append(_finding('minor', 'visual', number, f'{where} has room for more: its content ends {reach:.0%} of the '
                                                                'way down the page.'))
    if financial and not (page.get('footnote') or '').strip():
        findings.append(_finding('major', 'financial', number, f'{where}: the figures have no note on their currency, periods and '
                                                               'source. Save the pages again to rebuild it.'))
    return findings


def repeated_sentences(pages):
    """A finding for each page that repeats a long sentence of an earlier page word for word: Major, or Minor when the
    earlier page is in the Executive Summary (it sums up the pages after it)."""
    from .modules import readable

    seen, findings = {}, []
    for number, page in enumerate(pages, start=1):
        if page.get('layout') == 'qa' or page.get('section') == 'Appendix':
            continue
        text = f"{page.get('lede') or ''}. {readable(page.get('body') or '')}"
        mine = set()
        for sentence in SENTENCE.split(text):
            words = re.findall(r"[\w$%.,'-]+", sentence.lower())
            key = ' '.join(words).strip('.')
            if len(words) < REPEATED_WORDS or key in mine:
                continue
            mine.add(key)
            if key in seen:
                summary = pages[seen[key] - 1].get('section') == 'Executive Summary'
                findings.append(_finding(
                    'minor' if summary else 'major', 'editorial', number, f"Page {number} ({page.get('title')}) repeats a sentence of page {seen[key]}: "
                    f'"{" ".join(sentence.split())[:90]}…"', fix='Replace the repeated sentence with a point only this page '
                    'makes, from its own facts, or delete it.', ai=True))
                break
        for key in mine:
            seen.setdefault(key, number)
    return findings


def slide_texts(pptx_bytes):
    """The words of each PowerPoint slide: text boxes and tables (a chart's labels are drawn, not text)."""
    from pptx import Presentation

    found = []
    for slide in Presentation(io.BytesIO(pptx_bytes)).slides:
        parts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            elif getattr(shape, 'has_table', False) and shape.has_table:
                parts += [cell.text_frame.text for row in shape.table.rows for cell in row.cells]
        found.append('\n'.join(parts))
    return found


def parity_findings(pptx_bytes, document, slides, pages, words):
    """A Critical finding for each slide whose PowerPoint text is not all in the PDF: the two files must say the same."""
    findings = []
    texts = slide_texts(pptx_bytes)
    for index, text in enumerate(texts):
        info = slides[index] if index < len(slides) else {}
        shown = set(words(document[index].get_text())) if index < len(document) else set()
        gone = list(dict.fromkeys(w for w in words(text) if (len(w) >= 4 or any(c.isdigit() for c in w)) and w not in shown))
        if gone:
            number = info.get('page')
            where = f"Page {number} ({pages[number - 1].get('title') or 'untitled'})" if number and number <= len(pages) else \
                info.get('label') or f'Slide {index + 1}'
            findings.append(_finding('critical', 'visual', number, f'{where}: the PDF does not show everything in the PowerPoint '
                                                                   f'(missing: {", ".join(gone[:6])}). Save the pages again.'))
    return findings


# ---- prose against the approved financials -----------------------------------------------------------------

MONEY = r'(\(?-?[$€£]\s?\d[\d,]*(?:\.\d+)?\s?(?:million|billion|thousand|[mbk]\b)?\)?)'
METRICS = {'revenue': 'revenue', 'net revenue': 'revenue', 'sales': 'revenue', 'gross profit': 'grossProfit', 'sde': 'adjustedSde',
           'adjusted sde': 'adjustedSde', 'ebitda': 'adjustedEbitda', 'adjusted ebitda': 'adjustedEbitda'}
NAMED = r'((?:net |adjusted |gross |total |annual )?(?:revenue|sales|profit|sde|ebitda))'
VERB = r'(?:of|was|were|is|reached|totaled|totalled|came to|at|:)'
STATED = re.compile(rf'\b([\w-]+[ \t]+)?{NAMED}\s+{VERB}\s+(?:about |approximately )?{MONEY}', re.I)
LEADING = re.compile(rf'{MONEY}[ \t]+(?:in|of)[ \t]+((?:[\w-]+[ \t]+)?){NAMED}\b', re.I)
MARGIN = re.compile(r'\b(gross|sde|ebitda)\s+margin\s+(?:of|was|is|at|reached)\s+(\d+(?:\.\d+)?)\s?%'
                    r'|(\d+(?:\.\d+)?)\s?%\s+(gross|sde|ebitda)\s+margin', re.I)
# Words before "revenue" that make it another figure (one channel's, a product's, a month's).
PART = {'subscription', 'recurring', 'channel', 'retail', 'online', 'dtc', 'wholesale', 'marketplace', 'amazon', 'ad', 'monthly',
        'annualized', 'annualised', 'weekly', 'daily', 'service', 'product', 'advertising', 'affiliate', 'other', 'website',
        'direct', 'store', 'category', 'segment', 'incremental', 'international', 'domestic', 'gross', 'per', 'store'}
PARTS = '|'.join(sorted(PART - {'gross', 'per', 'other', 'ad'}, key=len, reverse=True))
# "DTC gross margin", "Amazon's gross margin"; "a 60% gross margin on direct orders", "... in the wholesale channel"
PART_BEFORE = re.compile(rf"\b(?:{PARTS})s?(?:['\u2019]s)?[ \t]+$", re.I)
# "The company's own website earns a 60% gross margin": the clause is about one channel
PART_SUBJECT = re.compile(rf'\b(?:{PARTS})s?\s+(?:earns?|has|have|makes?|carr(?:y|ies)|brings?|runs? at|works? at|sells? at)[^.;,]{{0,24}}$', re.I)
PART_AFTER = re.compile(rf'[ \t]+(?:on|for|in|from|through|via)[ \t]+(?:the[ \t]+|its[ \t]+)?(?:{PARTS})s?\b', re.I)
SCALE = {'m': 10 ** 6, 'million': 10 ** 6, 'b': 10 ** 9, 'billion': 10 ** 9, 'k': 10 ** 3, 'thousand': 10 ** 3}


def _amount(text):
    """(value, how far it may be rounded) of an amount as prose writes it."""
    match = re.search(r'(\d[\d,]*)(\.\d+)?\s?(million|billion|thousand|[mbk])?', text, re.I)
    whole, decimals, unit = match.groups()
    scale = SCALE.get((unit or '').lower(), 1)
    value = Decimal(whole.replace(',', '') + (decimals or '')) * scale
    step = Decimal(scale) / (10 ** (len(decimals) - 1) if decimals else 1)
    return -value if text.strip().startswith(('(', '-')) else value, step / 2 if unit else Decimal(1)


def approved_values(deal):
    """{metric: [every approved value]} and {margin name: [percentages]} of the approved financial review."""
    from .financial_pages import _periods, approved_review, share

    review = approved_review(deal)
    if review is None:
        return {}, {}
    periods, _addbacks = _periods(review, forecasts=True)
    values, margins = {}, {}
    for row, calc in periods:
        known = {'revenue': [row.get('revenue')], 'grossProfit': [row.get('grossProfit')],
                 'adjustedSde': [calc['adjustedSde'], row.get('sde')], 'adjustedEbitda': [calc['adjustedEbitda'], row.get('ebitda')]}
        for key, found in known.items():
            values.setdefault(key, []).extend(Decimal(str(v)) for v in found if v is not None)
        for name, key in (('gross', 'grossProfit'), ('sde', 'adjustedSde'), ('ebitda', 'adjustedEbitda')):
            margins.setdefault(name, []).extend(m for m in (share(v, row.get('revenue')) for v in known[key]) if m is not None)
    return values, margins


def contradictions(text, values, margins):
    """The figures in `text` said to be the company's revenue, gross profit, SDE, EBITDA or a margin that are none of the
    approved ones, as written."""
    found = []

    def check(metric, before, amount):
        key = METRICS.get(re.sub(r'^(?:total|annual)\s+', '', ' '.join(metric.lower().split())))
        if key is None and metric.lower().endswith('profit'):
            return
        if before and before.strip().lower() in PART:
            return
        approved = values.get(key) or []
        if not approved:
            return
        value, slack = _amount(amount)
        if not any(abs(abs(value) - abs(v)) <= slack for v in approved):
            found.append(amount.strip().rstrip('.,'))

    for match in STATED.finditer(text):
        check(match.group(2), match.group(1), match.group(3))
    for match in LEADING.finditer(text):
        check(match.group(3), match.group(2), match.group(1))
    for match in MARGIN.finditer(text):
        name, number = (match.group(1) or match.group(4)).lower(), match.group(2) or match.group(3)
        if PART_BEFORE.search(text[:match.start()]) or PART_SUBJECT.search(text[:match.start()]) or PART_AFTER.match(text, match.end()):
            continue  # one channel's or product's margin
        slack = 0.55 if '.' not in number else 0.06
        if margins.get(name) and not any(abs(float(number) - abs(m)) <= slack for m in margins[name]):  # the sign of a loss is written in words or a dash
            found.append(f'{number}%')
    return list(dict.fromkeys(found))
