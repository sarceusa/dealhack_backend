"""Checks of a whole CIM against its brokerage, its seller and its interview (D91), done by code on the finished PowerPoint and PDF:

* another brokerage's name, logo or colours, and a colour or font that is not the brand's;
* the seller's private email address or phone number on a slide a buyer sees;
* every interview answer the buyers may read is in the appendix, whole;
* large empty areas, columns that end far apart, and chart labels too small to read.

What gives away another client or the seller's private details is Critical: it blocks approval and cannot be waived."""
import hashlib
import io
import re

from .visual_qa import POINTS, _finding

APPENDIX = 'Appendix'
LEFT, RIGHT, TOP, BOTTOM = 0.55, 12.78, 1.35, 6.75  # inches: where a page's content stands
CELL = 0.1
EMPTY_MINOR, EMPTY_MAJOR = 0.3, 0.45  # the largest empty rectangle, as a share of the content area
UNEVEN = 0.3  # how far apart two columns of the appendix may end, as a share of the content height
MIN_CHART_TEXT = 8.9
HEX_IN_XML = re.compile(rb'srgbClr val="([0-9A-Fa-f]{6})"')
FONT_IN_XML = re.compile(rb'<a:latin typeface="([^"]+)"')


# ---- one rendered slide ----------------------------------------------------------------------------------------------------

def largest_gap(pdf_page, info):
    """The largest empty rectangle of the content area, as a share of it. Text, pictures, charts, tables and filled panels count as
    content; rules and hairlines do not."""
    columns, rows = round((RIGHT - LEFT) / CELL), round((BOTTOM - TOP) / CELL)
    full = [[False] * columns for _ in range(rows)]

    def mark(x0, y0, x1, y1, pad=0.12):
        for r in range(max(0, int((y0 - pad - TOP) / CELL)), min(rows, int((y1 + pad - TOP) / CELL) + 1)):
            for c in range(max(0, int((x0 - pad - LEFT) / CELL)), min(columns, int((x1 + pad - LEFT) / CELL) + 1)):
                full[r][c] = True
    for block in pdf_page.get_text('dict')['blocks']:
        for line in block.get('lines') or []:
            if any(s['text'].strip() for s in line['spans']):
                mark(*(v / POINTS for v in line['bbox']))
    for e in info.get('elements') or []:
        if e['role'] in ('chart', 'table', 'picture', 'panel', 'tile', 'logo') and e['w'] > 0.05 and e['h'] > 0.05:
            mark(e['x'], e['y'], e['x'] + e['w'], e['y'] + e['h'], 0)
    best, heights = 0, [0] * columns
    for row in full:
        heights = [0 if taken else h + 1 for h, taken in zip(heights, row)]
        stack = []
        for c, height in enumerate([*heights, 0]):
            start = c
            while stack and stack[-1][1] >= height:
                start, high = stack.pop()
                best = max(best, high * (c - start))
            stack.append((start, height))
    return best / (columns * rows)


def column_ends(pdf_page):
    """[left, right]: how far down (inches) the text of each half of the slide goes; None for a half without text."""
    ends = [None, None]
    for block in pdf_page.get_text('dict')['blocks']:
        for line in block.get('lines') or []:
            x0, _y0, _x1, y1 = (v / POINTS for v in line['bbox'])
            if TOP < y1 <= BOTTOM and any(s['text'].strip() for s in line['spans']):
                side = int(x0 > (LEFT + RIGHT) / 2)
                ends[side] = max(ends[side] or 0, y1)
    return ends


def small_chart_text(pdf_page, info):
    """The smallest readable text inside the slide's charts when it is under MIN_CHART_TEXT, or None."""
    charts = [e for e in info.get('elements') or [] if e['role'] == 'chart']
    sizes = []
    for block in pdf_page.get_text('dict')['blocks'] if charts else []:
        for line in block.get('lines') or []:
            x, y = (line['bbox'][0] + line['bbox'][2]) / 2 / POINTS, (line['bbox'][1] + line['bbox'][3]) / 2 / POINTS
            if any(e['x'] <= x <= e['x'] + e['w'] and e['y'] <= y <= e['y'] + e['h'] for e in charts):
                sizes += [(s['size'], s['text'].strip()) for s in line['spans'] if s['text'].strip()]
    small = min(sizes, default=None)
    return small if small and small[0] < MIN_CHART_TEXT else None


def slide_findings(document, slides, pages):
    """[finding] of the layout of each rendered slide."""
    found = []
    appendix = [i for i, s in enumerate(slides) if s.get('page') and s['page'] <= len(pages) and pages[s['page'] - 1].get('section') == APPENDIX]
    for index, pdf_page in enumerate(document):
        info = slides[index] if index < len(slides) else {}
        number = info.get('page')
        if info.get('kind') != 'content' or not number or number > len(pages):
            continue
        where = f"Page {number} ({pages[number - 1].get('title') or 'untitled'})"
        if index in appendix:
            left, right = column_ends(pdf_page)
            if left and right and index != appendix[-1] and abs(left - right) > UNEVEN * (BOTTOM - TOP):
                found.append(_finding('minor', 'visual', number, f'{where}: the two columns of slide {index + 1} end far apart. Save the pages again to set them even.'))
            continue
        gap = largest_gap(pdf_page, info)
        if gap >= EMPTY_MINOR:
            found.append(_finding('major' if gap >= EMPTY_MAJOR else 'minor', 'visual', number, f'{where} has a large empty area ({gap:.0%} of the page).',
                                  fix='Add a fact or a chart to the page, or join it with the page next to it.'))
        small = small_chart_text(pdf_page, info)
        if small:
            found.append(_finding('major', 'visual', number, f'{where}: a chart label is too small to read ("{small[1][:40]}", {small[0]:.0f} pt). Remove an item from the chart or shorten its labels.'))
    return found


# ---- the brand ------------------------------------------------------------------------------------------------------------

def _parts(presentation):
    """[(slide index, xml bytes, [picture bytes])]: each slide with the charts on it."""
    for index, slide in enumerate(presentation.slides):
        xml, pictures = [slide.part.blob], []
        for relation in slide.part.rels.values():
            if relation.is_external:
                continue
            if relation.reltype.endswith('/chart'):
                xml.append(relation.target_part.blob)
            elif relation.reltype.endswith('/image'):
                pictures.append(relation.target_part.blob)
        yield index, b''.join(xml), pictures


def _other_marks(organization):
    """({colour: brokerage}, {logo digest: brokerage}) of the other brokerages: their own main and accent colours and logos."""
    from .branding import logo_bytes
    from .pptx_builder import DEFAULT_THEME, theme_for

    colours, logos = {}, {}
    for other in type(organization).objects.exclude(id=organization.id):
        theme = theme_for(other)
        for key in ('primary', 'accent'):
            if theme[key].upper() != DEFAULT_THEME[key].upper():
                colours[theme[key].upper()] = other.name
        logo = logo_bytes(other)
        if logo:
            logos[hashlib.sha256(logo).hexdigest()] = other.name
    return colours, logos


def brand_findings(deal, pptx_bytes, slides, theme, brand):
    """[finding]: another brokerage's logo or colours, and a colour or font outside the brand's own."""
    from pptx import Presentation

    from .drawing import tokens

    organization = deal.organization
    own = {str(v).upper() for v in (*tokens(theme).values(), *theme.values()) if re.fullmatch(r'[0-9A-Fa-f]{6}', str(v))} | {'FFFFFF', '000000'}
    colours, logos = _other_marks(organization)
    mine = hashlib.sha256(brand['logo']).hexdigest() if brand.get('logo') else None
    strange, fonts, found = {}, {}, []
    for index, xml, pictures in _parts(Presentation(io.BytesIO(pptx_bytes))):
        number = (slides[index] if index < len(slides) else {}).get('page')
        for picture in pictures:
            digest = hashlib.sha256(picture).hexdigest()
            if digest in logos and digest != mine:
                found.append(_finding('critical', 'visual', number, f"Slide {index + 1} carries the logo of another brokerage ({logos[digest]}). Replace it in Images or in the brand's settings."))
        for colour in {c.decode().upper() for c in HEX_IN_XML.findall(xml)} - own:
            strange.setdefault(colour, []).append(index + 1)
        for font in {f.decode() for f in FONT_IN_XML.findall(xml)}:
            if not font.startswith('+') and font not in (theme['font'], theme.get('headingFont')):
                fonts.setdefault(font, []).append(index + 1)
    for colour, where in strange.items():
        if colour in colours:
            found.append(_finding('critical', 'visual', None, f'The deck uses the colour #{colour} of another brokerage ({colours[colour]}) on slide {where[0]}. Save the pages again to draw it in this brand.'))
    left = {c: w for c, w in strange.items() if c not in colours}
    if left:
        found.append(_finding('minor', 'visual', None, f"Colours outside the brand's palette: {', '.join('#' + c for c in sorted(left)[:5])} (slide {min(w[0] for w in left.values())}). Save the pages again to redraw them."))
    if fonts:
        found.append(_finding('major', 'visual', None, f"Fonts that are not the brand's: {', '.join(sorted(fonts)[:4])} (slide {min(w[0] for w in fonts.values())}). Save the pages again to redraw them."))
    return found


# ---- names and private details in the text -----------------------------------------------------------------------------------

def _digits(text):
    return re.sub(r'\D', '', str(text or ''))


def private_details(deal, brand, texts):
    """[(slide index, what)]: the seller's own email address or phone number in the text of a slide. A detail that is also the
    brokerage's published contact is not private."""
    contact = ' '.join(str(v) for v in (brand.get('contact') or {}).values()).lower()
    email, phone = (deal.owner_email or '').strip().lower(), _digits(deal.owner_phone)[-10:]
    found = []
    for index, text in enumerate(texts):
        if email and '@' in email and email not in contact and email in text.lower():
            found.append((index, 'email address'))
        if len(phone) >= 7 and phone not in _digits(contact):
            numbers = [_digits(m) for m in re.findall(r'\+?\(?\d[\d().\s-]{5,18}\d', text)]
            if any(n.endswith(phone) for n in numbers):
                found.append((index, 'phone number'))
    return found


def text_findings(deal, brand, texts, slides, pages):
    from .branding import named_brand, other_brands

    names, found = other_brands(deal.organization), []
    for index, text in enumerate(texts):
        number = (slides[index] if index < len(slides) else {}).get('page')
        appendix = bool(number and number <= len(pages) and pages[number - 1].get('section') == APPENDIX)
        other = named_brand(text, names, f'{deal.organization.name} {deal.company_name}')
        if other:
            found.append(_finding('major' if appendix else 'critical', 'editorial', number, f'Slide {index + 1} names another brokerage ({other}).',
                                  fix='Take the name out of the interview answer.' if appendix else 'Take the name out of the page.'))
    found += [_finding('critical', 'editorial', (slides[i] if i < len(slides) else {}).get('page'), f"Slide {i + 1} shows the seller's private {what}. Remove it from the page or the interview answer.")
              for i, what in private_details(deal, brand, texts)]
    return found


# ---- the interview in the appendix ---------------------------------------------------------------------------------------------

def _plain(text):
    return re.findall(r'[^\W_]+', str(text or '').lower())


def appendix_findings(deal, document, slides, pages):
    """Every answer the buyers may read is in the appendix from its first words to its last."""
    from interviews.blocks import tabular

    from .outline import _buyer_answers

    if not any(p.get('key') == 'executive-summary' for p in pages):  # pages a broker typed, not a composed CIM
        return []
    answers = [q for q in _buyer_answers(deal.interviews.order_by('-created_at').first()) if not tabular(q.kind)]
    shown = ' '.join(_plain(' '.join(document[i].get_text() for i, s in enumerate(slides) if i < len(document) and s.get('page') and s['page'] <= len(pages)
                                     and pages[s['page'] - 1].get('section') == APPENDIX)))
    lost = []
    for question in answers:
        said = _plain(re.sub(r'^[A-Z][A-Z0-9 &/-]{2,40}\s*\|\s*', '', question.answer.strip()))
        if said and not (' '.join(said[:4]) in shown and ' '.join(said[-3:]) in shown and set(said) <= set(shown.split(' '))):
            lost.append(' '.join(question.prompt.split())[:70])
    if not lost:
        return []
    return [_finding('major', 'editorial', None, f"{len(lost)} interview answer{'s are' if len(lost) > 1 else ' is'} missing from the appendix or cut short: {'; '.join(lost[:3])}. Press REGENERATE CIM to rebuild the appendix.")]


def findings(cim, slides, pdf_bytes, pptx_bytes):
    """[finding] of the whole version, for the Principal Editor's review."""
    import pymupdf

    from .pptx_builder import brand_for, theme_for
    from .visual_qa import slide_texts

    deal, pages = cim.deal, cim.pages
    theme, brand = theme_for(deal.organization), brand_for(deal.organization)
    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as document:
        found = slide_findings(document, slides, pages) + appendix_findings(deal, document, slides, pages)
    if pptx_bytes:
        found += brand_findings(deal, pptx_bytes, slides, theme, brand) + text_findings(deal, brand, slide_texts(pptx_bytes), slides, pages)
    return found
