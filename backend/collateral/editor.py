"""The CIM's Principal Editor (Track B5): every rendered version is checked before a broker can approve it.

After the PDF is rendered (collateral.cim.render) this job runs, and the version stays in QA (not approvable) until it
finishes. It:

1. checks the rendered pages against the slide plan, without AI: text cut off at the slide's edge (words of a text
   box missing from the PDF), text running past its box onto what is below it, substitute fonts (the deck is set in
   Calibri and Cambria, which the server draws with the metric-compatible Carlito and Caladea), empty pages,
   placeholder or internal text on buyer pages, and key figures missing from the rendered financial pages;
2. checks the prose pages' figures against the company's information (the approved financials, the seller's
   buyer-ready answers, verified research and the deal's facts): a figure none of them gives is Major;
3. has an AI review the prose pages a few at a time (unsupported claims, figures that differ from the facts,
   repetition, tone, unclear sentences), each finding with a suggested fix. The AI can raise Major or Minor findings
   only: Critical comes from the code's checks alone, and a Critical finding can never be waived;
4. corrects the flagged prose pages automatically, at most MAX_ROUNDS times from one save: the corrected pages become
   a new version, which is rendered and reviewed again. A correction is applied only while the reviewed version is
   still the latest, and only when the AI's corrected text passes the same checks as the writer's.

After step 1 a model that can see images looks at the rendered page images (OM-07 "B6", IMG-02), IMAGES_PER_CALL at a
time: overlapping, cut-off or unreadable elements, poor or irrelevant images, empty areas, colours off the brand.
Its findings are Major or Minor visual findings, waived like the others; they are never "corrected" by rewriting the
text. Without an approved vision model, or when the AI cannot run, the image review is skipped and the editor's
status says so (editor_state()['images']); approval is not held up by it.

When the AI review cannot run (rate limit, budget, set-up), the version still gets its code checks and a Major finding
says which pages the review did not read, so nothing reaches a buyer unreviewed without the broker's say. Findings of
the editor are marked with category CATEGORY; a page's problem and its suggested fix are one message.
"""
import json
import re
import unicodedata
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from dealhack.services.jobs import create_job
from dealhack.tasks import enqueue, handler
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json, vision_available
from operations.models import Job

from .blocks import block_lines
from .facts import facts_of
from .modules import LIMITS_TEXT, readable
from .financial_pages import KEYS as FINANCIAL_KEYS
from .listing_rules import FIGURE_RE
from .models import CimVersion, ReviewItem
from .writer import (EXECUTIVE, INTERNAL_RE, MAX_HEADLINE, _company, _normalize, _reason, _research, _tidy, key_figures,
                     unsupported)

KIND = 'cim_editor_review'
FIX_KIND = 'cim_editor_fix'
MAX_ROUNDS = 2  # automatic correction rounds from one save
REVIEW_CHUNK = 3  # prose pages per AI review call, so each request stays small (free-plan token limits)
IMAGE_KIND = 'cim_image_review'
IMAGES_PER_CALL = 3  # page images per AI call (keeps each request small)
CATEGORY = 'Principal Editor'
APPENDIX = 'Appendix'
POINTS = 72
COMPOSED_ROLES = ('card', 'stat', 'step', 'takeaway', 'sidebar', 'entry', 'row', 'milestone')  # the modules of a composed page (D85)
TEXT_ROLES = ('text', 'qa', 'tile', 'point') + COMPOSED_ROLES
# Renderer j1's drawing roles under the names the page checks know (text on a shape belongs to the shape).
DRAWN_AS = {'words': 'text', 'graph': 'chart', 'grid': 'table', 'photo': 'picture', 'shape': 'panel', 'free': 'panel'}
SOLID_ROLES = ('point', 'table', 'chart', 'picture', 'tile', 'logo') + COMPOSED_ROLES
PROSE_LAYOUTS = ('', 'text', 'text-image')
MAX_FINDINGS_PER_PAGE = 4  # in one reply; a page's findings are then shown as one
PROBLEM_CHARS = 200  # the problem shown on the QA card (the fixes are kept whole for the correction)
MAX_FACTS, FACT_CHARS, MAX_RESEARCH = 24, 500, 12
SHARED_FACTS, SHARED_CHARS = 140, 170  # the company's other facts, short, so a true claim is never called unsupported
# Fonts the deck may be drawn with: the brand fonts (Calibri, Arial; Cambria in older versions), their metric-compatible
# stand-ins, and the symbol fonts LibreOffice uses for bullets.
FONTS = ('calibri', 'arial', 'cambria', 'carlito', 'liberationsans', 'caladea', 'dejavu', 'opensymbol', 'symbol')
# The brand fonts and their stand-ins. DejaVu and the symbol fonts only stand in for characters these lack: a page drawn
# without any of these was drawn in a substitute, because the server lacks the CIM fonts (D103).
BRAND_FONTS = FONTS[:6]
PLACEHOLDER_RE = re.compile(
    r'lorem ipsum|\[(?:insert|add|enter|placeholder|tbd|tbc|company name|name)\b[^\]]*\]|\{\{[^}]*\}\}|\bTBD\b|\bTBC\b'
    r'|\bplaceholder\b|\bas an ai\b|language model|seller interview: \d+ answered|financial review version', re.I)
WORD = re.compile(r'[^\W_]+')
SLIDE_NAMES = {'cover': 'The cover', 'notice': 'The Important Notice', 'contents': 'The contents slide',
               'divider': 'A section divider', 'about': 'The About Us slide'}

REVIEW_SYSTEM = (
    'You are the Principal Editor of an investment bank. You review pages of a Confidential Information Memorandum '
    '(CIM) before it goes to buyers, against the FACTS given with them. Report only real problems a careful banker '
    'would fix:\n'
    '(A claim is supported when any of the page\'s facts, companyFacts, figures, research or company says it. A figure '
    'marked as management\'s estimate is supported when the page attributes it to management once. The introduction opens '
    'with "<brokerage> presents <company>": that is correct.)\n'
    '- a claim, reason or effect the facts do not support (for example "reflecting strong loyalty", "driven by '
    'demand");\n'
    '- a figure, name or date that differs from the facts;\n'
    '- internal or placeholder wording, first person, questions, hype words;\n'
    '- repetition, unclear or ungrammatical sentences, a headline the page text does not bear out;\n'
    '- below investment-bank standard: vague superlatives or filler, a highlight or growth point with no figure where '
    'the facts give one, units or tense used inconsistently, a market claim that no research supports. The app prints the source lines and '
    'the company\'s name itself: never ask for a "Source:" line in the text;\n'
    '- weak composition: two cards that say the same thing, a card title that does not match its text, a lede or '
    'takeaway that is generic ("A strong business") rather than specific to the page;\n'
    '- no analysis: a page that lists facts without saying what they mean for a buyer, or that would read the same for '
    'any other company;\n'
    '- management\'s own estimate given as a verified result (attribute it to management inside the sentence, never as a label on a '
    'line of its own).\n'
    '(The growth page\'s When column orders the steps by what each waits for and is labelled "not a commitment": never ask to remove '
    'or empty it, nor any other cell.)\n'
    'Give at most one finding per page, covering all its problems: "page", "severity" ("major" when a buyer could be '
    'misled or the page is not presentable, "minor" for style), "problem" (one sentence of at most 25 words, quoting '
    'at most 8 words of the page) and "fix" (exactly what to change, without new facts). A page with no problem gets '
    'no finding. Return ONLY JSON: {"findings": [{"page": n, "severity": "major", "problem": "...", "fix": "..."}]}.'
)
IMAGE_SYSTEM = (
    'You are the Principal Editor of an investment bank. You look at rendered slides of a Confidential Information '
    'Memorandum (CIM) before it goes to buyers, one image per page, in the order listed. Report only real problems a '
    'careful banker would fix: elements that overlap, are cut off or cannot be read; pictures that are blurred, '
    'distorted, badly cropped or unrelated to the page; a stock-looking photo that a buyer would take for the '
    'company\'s own people, products or premises; chart labels that collide or cannot be read; a table with misaligned '
    'columns; large empty areas; a page that looks unbalanced or cluttered beside the others; a logo that is stretched '
    'or cut. The standard is a leading investment bank\'s memorandum. Do not judge the wording. Give at most one finding per page: "page", "severity" ("major" when the page is '
    'not presentable to a buyer, "minor" otherwise), "problem" (one sentence of at most 25 words) and "fix" (what to '
    'change). A page with no problem gets no finding. Return ONLY JSON: '
    '{"findings": [{"page": n, "severity": "major", "problem": "...", "fix": "..."}]}.'
)
NO_VISION = 'Image review not run: no approved vision model. The page images had the automatic layout checks only.'

FIX_SYSTEM = (
    'You are the Principal Editor of a Confidential Information Memorandum (CIM). Apply each fix to its page and '
    'change nothing else. Never add facts, figures, names or claims; delete the words a fix names when it says so, '
    'and remove every figure listed under "remove" (with the words that only explain it). Keep the headline (one line, '
    'at most 12 words) unless a fix is about it. A fix that adds something replaces weaker words: no card, cell or page may '
    'get longer than it was. A body with "## Cards", "## Figures", "## Steps", "## Table" or '
    '"## Takeaway", "## Timeline" or "## Chart" lines keeps that structure exactly: one "• Title: text" line per card, '
    'step or milestone, "• value | label | note" per figure, "| a | b |" per table row, "• label | value" per chart '
    'item, "Label: text" for the takeaway. ' + LIMITS_TEXT + ' Return ONLY JSON: {"pages": '
    '[{"page": n, "headline": "...", "body": "..."}]} with each page you were given.'
)


# ---- the slide plan the render is checked against ----------------------------------------------------

def _slide_label(spec, index):
    if spec.get('page'):
        return f"page {spec['page']}"
    return SLIDE_NAMES.get(spec.get('kind'), f'Slide {index + 1}')


def slide_info(plan):
    """What the rendered PDF is checked against, per slide: its page number (None for the cover and the brand's
    slides), its kind and the geometry (inches) of its elements, with the text of the text boxes."""
    info = []
    for index, spec in enumerate(plan):
        elements = []
        for element in spec.get('elements') or []:
            x, y, w, h = element.get('shown') or (element[k] for k in ('x', 'y', 'w', 'h'))  # a picture inside its box
            item = {'role': element['role'], 'x': x, 'y': y, 'w': w, 'h': h}
            item['role'] = DRAWN_AS.get(item['role'], item['role'])
            if (element['role'] in TEXT_ROLES or element['role'] in DRAWN_AS) and element.get('text'):
                item['text'] = str(element['text'])
                if element.get('size'):
                    item['size'] = element['size']
            elements.append(item)
        info.append({'page': spec.get('page'), 'kind': spec.get('kind', ''), 'label': _slide_label(spec, index),
                     'elements': elements})
    return info


# ---- checks of the rendered pages --------------------------------------------------------------------

def _finding(severity, check, page, message, fix='', **extra):
    return {'severity': severity, 'check': check, 'page': page, 'message': message, 'fix': fix, **extra}


def _words(text):
    return WORD.findall(unicodedata.normalize('NFKC', text or '').casefold())


def _squash(text):
    return ' '.join(unicodedata.normalize('NFKC', text or '').casefold().split())


def _lines(pdf_page):
    found = []
    for block in pdf_page.get_text('dict')['blocks']:
        if block.get('type') != 0:
            continue
        for line in block['lines']:
            spans = [s for s in line['spans'] if s['text'].strip()]
            if spans:
                found.append({'text': ''.join(s['text'] for s in line['spans']), 'bbox': line['bbox'],
                              'size': max(s['size'] for s in spans)})
    return found


def _font_names(pdf_page):
    names = set()
    for font in pdf_page.get_fonts():
        base = re.sub(r'^[A-Z]{6}\+', '', str(font[3] or ''))
        family = re.split(r'[-,]', base)[0].strip()
        if family:
            names.add(family)
    return names


def _allowed_font(name, allowed=FONTS):
    return name.replace(' ', '').lower().startswith(allowed)


def _missing(info, rendered_text):
    """Words of the slide's text boxes that are not on the rendered page (cut off at the slide's edge)."""
    rendered = set(_words(rendered_text))
    expected = [w for e in info['elements'] if e.get('text') for w in _words(e['text'])
                if len(w) >= 3 or any(c.isdigit() for c in w)]
    return list(dict.fromkeys(w for w in expected if w not in rendered))


def _inside(x, y, element):
    left, top = element['x'] * POINTS, element['y'] * POINTS
    return left <= x <= left + element['w'] * POINTS and top <= y <= top + element['h'] * POINTS


def _spilled(info, lines):
    """Rendered lines of a text box that sit below the box (its text ran past it). A line is matched to the box whose
    text holds it; lines inside a table, chart, tile or picture are theirs, not a text box's."""
    boxes = [e for e in info['elements'] if e.get('text') and e['role'] in ('text', 'qa')]
    solid = [e for e in info['elements'] if e['role'] in SOLID_ROLES]
    found = []
    for line in lines:
        text = _squash(line['text'])
        if len(text) < 8:
            continue
        x0, y0, x1, y1 = line['bbox']
        middle = ((x0 + x1) / 2, (y0 + y1) / 2)
        if any(_inside(*middle, e) for e in solid) or any(text in _squash(e['text']) and _inside(*middle, e) for e in info['elements'] if e.get('text')):
            continue
        owners = [e for e in boxes if text in _squash(e['text'])
                  and x0 < (e['x'] + e['w']) * POINTS and x1 > e['x'] * POINTS]
        if not owners or any(_inside(*middle, e) for e in owners):
            continue
        above = [e for e in owners if e['y'] * POINTS <= y0]  # the line belongs to the nearest box above it
        owner = max(above, key=lambda e: e['y']) if above else None
        if owner and y1 > (owner['y'] + owner['h']) * POINTS + max(4, 0.3 * line['size']):
            found.append(' '.join(line['text'].split()))
    return found


def _kpi_values(page):
    """The key figures a rendered page must show. Tiles under a table (the P&L's margins) are drawn only when they fit
    below it, so they are not required."""
    if (page.get('layout') or '') == 'table':
        return []
    return [(item.get('label', ''), str(item['value'])) for block in page.get('blocks') or []
            if block.get('type') == 'kpis' for item in block.get('items') or [] if item.get('value')]


def rendered_findings(pdf_bytes, slides, pages, pptx_bytes=None):
    """[finding] from the rendered PDF, checked slide by slide against `slides` (slide_info of the version's plan).
    A buyer page's problem is Critical where the broker can fix it; the cover and the brand's slides (Important
    Notice, About Us) come from the owner console, so their problems are Major."""
    import pymupdf

    from .visual_qa import page_checks, parity_findings

    findings, fonts, bare = [], {}, False
    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as document:
        if pptx_bytes:
            findings += parity_findings(pptx_bytes, document, slides, pages, _words)
        appendix = [i for i, s in enumerate(slides) if s.get('page') and s['page'] <= len(pages)
                    and pages[s['page'] - 1].get('section') == APPENDIX]
        for index, pdf_page in enumerate(document):
            info = slides[index] if index < len(slides) else {'page': None, 'kind': '', 'label': f'Slide {index + 1}',
                                                                'elements': []}
            number = info.get('page')
            page = pages[number - 1] if number and number <= len(pages) else {}
            where = f"Page {number} ({page.get('title') or 'untitled'})" if number else info.get('label') or f'Slide {index + 1}'
            severe = 'critical' if number else 'major'
            lines = _lines(pdf_page)
            text = '\n'.join(line['text'] for line in lines)
            names = _font_names(pdf_page)
            branded = any(_allowed_font(n, BRAND_FONTS) for n in names)
            for name in names:
                if not _allowed_font(name, FONTS if branded else BRAND_FONTS):
                    fonts.setdefault(name, []).append(index + 1)
            bare = bare or bool(names) and not branded
            if not text.strip() and not pdf_page.get_images():
                findings.append(_finding(severe, 'visual', number, f'{where} is empty on the rendered slide. Save the pages '
                                                                    'again to render it, or remove the page.'))
                continue
            findings += page_checks(pdf_page, index, info, page, page.get('key') in FINANCIAL_KEYS,
                                    last_appendix=index in appendix)
            gone = _missing(info, text)
            if gone:
                findings.append(_finding(
                    severe, 'visual', number,
                    f'{where}: text is cut off at the edge of the slide (missing: {", ".join(gone[:6])}'
                    f'{"…" if len(gone) > 6 else ""}).',
                    fix='Shorten the page text by about a third so it fits its box.' if number else
                    'Shorten this text in the owner console (brand settings).', layout=True))
            spilled = _spilled(info, lines)
            if spilled:
                findings.append(_finding(
                    'major', 'visual', number,
                    f'{where}: text runs past its box ("{spilled[0][:60]}") and can overlap what is below it.',
                    fix='Shorten the page text by about a third so it fits its box.' if number else
                    'Shorten this text in the owner console (brand settings).', layout=True))
            if page.get('section') != APPENDIX:
                placeholder = PLACEHOLDER_RE.search(text)
                if placeholder:
                    findings.append(_finding(severe, 'editorial', number,
                                             f'{where} shows placeholder or internal text: "{placeholder.group(0)}".',
                                             fix=f'Replace or delete "{placeholder.group(0)}".'))
            if page.get('key') in FINANCIAL_KEYS:
                shown = _squash(text)
                for label, value in _kpi_values(page):
                    if _squash(value) not in shown:
                        findings.append(_finding('critical', 'financial', number,
                                                 f'{where}: the figure {value} ({label}) is missing from the rendered '
                                                 'slide. Save the pages again to rebuild the financial pages.'))
    if fonts:
        names = ', '.join(sorted(fonts))
        slides_with = sorted({n for numbers in fonts.values() for n in numbers})
        listed = ', '.join(str(n) for n in slides_with[:8]) + ('…' if len(slides_with) > 8 else '')
        if bare:  # whole slides in a substitute: their lines no longer fit the boxes measured for the brand font (D103)
            findings.append(_finding('critical', 'visual', None,
                                     f'The PDF was drawn with a substitute font ({names}) on slide{"s" if len(slides_with) > 1 else ""} '
                                     f'{listed}: the server is missing the CIM fonts (Carlito and Caladea), so text runs past '
                                     'its boxes. An administrator must install them; then make the CIM again.'))
        else:
            findings.append(_finding('major', 'visual', None,
                                     f'The PDF was drawn with a substitute font ({names}) on slide{"s" if len(slides_with) > 1 else ""} '
                                     f'{listed}, so its line breaks can differ from the PowerPoint. Check those slides; an '
                                     'administrator can install the CIM fonts (Carlito and Caladea) on the server.'))
    return findings


# ---- checks of the text --------------------------------------------------------------------------

def prose_pages(pages):
    """[(page number, page)] of the pages written as prose: outside the appendix, not a financial page."""
    return [(n, p) for n, p in enumerate(pages, start=1)
            if p.get('section') != APPENDIX and p.get('key') not in FINANCIAL_KEYS
            and (p.get('layout') or '') in PROSE_LAYOUTS and (p.get('body') or p.get('headline'))]


def _page_text(page):
    return '\n'.join(p for p in (page.get('headline') or '', page.get('lede') or '', page.get('body') or '') if p).strip()


def _approved_figures(deal):
    """Every figure of the approved financial review as text: each period's amounts with the calculated and adjusted
    SDE and EBITDA, their margins and year-on-year changes, the accepted add-backs, and the asking price and reported
    earnings. A CIM built before the page keys (B3) has financial pages without blocks, so these are always allowed."""
    from deals.financials import _rows_for_calc, compute_period, period_key, review_addbacks

    from .financial_pages import approved_review

    amounts, ratios = [deal.asking_price, deal.reported_earnings], []
    review = approved_review(deal)
    if review is not None:
        addbacks = [a for a in review_addbacks(review, objects=True) if a['accepted']]
        rows = sorted(_rows_for_calc(review), key=lambda r: period_key(r['year']))
        for row in rows:
            computed = compute_period(row, addbacks)
            values = {k: v for k, v in {**row, **computed}.items()
                      if k != 'year' and isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)}
            amounts += values.values()
            if row.get('revenue'):
                ratios += [Decimal(str(v)) / Decimal(str(row['revenue'])) for k, v in values.items() if k != 'revenue']
        years = [r for r in rows if r.get('revenue')]
        for before, after in zip(years, years[1:]):
            for key in ('revenue', 'grossProfit', 'sde', 'ebitda'):
                if before.get(key) and after.get(key) is not None:
                    ratios.append((Decimal(str(after[key])) - Decimal(str(before[key]))) / abs(Decimal(str(before[key]))))
        amounts += [a['amount'] for a in addbacks]
    return ([f'${abs(Decimal(str(v))):.0f}' for v in amounts if v is not None]
            + [f'{r * 100:.1f}%' for r in ratios] + [f'{abs(r) * 100:.1f}%' for r in ratios if r < 0])


def material(deal, pages):
    """The company's information a prose page may draw on: the deal's facts, the seller's buyer-ready answers, the
    verified research, every figure of the approved financial review, and the financial pages' figures."""
    from .datasets import worked_out
    from .outline import _buyer_answers

    interview = deal.interviews.order_by('-created_at').first()
    parts = [str(v) for v in _company(deal).values()]
    parts += [f'{q.prompt} {q.answer}' for q in _buyer_answers(interview)]
    parts += [item.statement for items in _research(deal).values() for item in items]
    parts += key_figures(deal) + _approved_figures(deal)
    for page in pages:
        if page.get('key') in FINANCIAL_KEYS:
            parts.append(page.get('body') or '')
            for block in page.get('blocks') or []:
                parts += block_lines(block)
    parts += worked_out(pages)
    return '\n'.join(parts)


def _as_written(tokens, text):
    """Each figure as the page writes it ("$4,500,000", not "$4500000"); figure_tokens drops spaces and commas."""
    written = {}
    for match in FIGURE_RE.finditer(_normalize(text)):
        raw = match.group(0).strip()
        written.setdefault(raw.replace(' ', '').replace(',', ''), raw)
    return [written.get(token, token) for token in tokens]


def figure_findings(deal, pages, source=None):
    """A Major finding for each prose page with figures the company's information does not give, and a Critical one where
    the text contradicts the approved financials (a revenue, SDE, EBITDA or margin that no period has)."""
    from .visual_qa import approved_values, contradictions

    source = material(deal, pages) if source is None else source
    values, margins = approved_values(deal)
    findings = []
    for number, page in prose_pages(pages):
        wrong = contradictions(readable(_page_text(page)), values, margins)
        if wrong:
            listed = ', '.join(wrong[:6])
            findings.append(_finding(
                'critical', 'financial', number, f"Page {number} ({page.get('title') or 'untitled'}) contradicts the approved "
                f'financial review: {listed}.', fix=f'Correct {listed} to the approved figure for that period, or remove it.',
                remove=wrong))
        extra = _as_written(unsupported(_page_text(page), source), _page_text(page))
        if extra:
            listed = ', '.join(extra[:8])
            findings.append(_finding(
                'major', 'financial', number,
                f"Page {number} ({page.get('title') or 'untitled'}): figures that are not in the company's information: "
                f'{listed}.',
                fix=f'Remove or correct {listed}: use only figures from the approved financials, the seller\'s answers '
                    'and verified research.', remove=extra))
    return findings


# ---- the AI review -------------------------------------------------------------------------------

def review_problem(text, allowed):
    """Why the reviewer's reply cannot be used, or None."""
    shape = 'expected {"findings": [{"page": n, "severity": "major", "problem": "...", "fix": "..."}]}'
    try:
        data = extract_json(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        return shape
    per_page = {}
    for entry in data['findings']:
        if not isinstance(entry, dict):
            return shape
        page = entry.get('page')
        if not isinstance(page, int) or isinstance(page, bool) or page not in allowed:
            return f'page {page} is not one of the pages to review ({", ".join(str(n) for n in sorted(allowed))})'
        if entry.get('severity') not in ('major', 'minor'):
            return 'severity must be "major" or "minor"'
        for field in ('problem', 'fix'):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                return f'each finding needs a "{field}"'
            if len(value) > 600:
                return f'keep each "{field}" under 600 characters'
        per_page[page] = per_page.get(page, 0) + 1
        if per_page[page] > MAX_FINDINGS_PER_PAGE:
            return f'at most {MAX_FINDINGS_PER_PAGE} findings per page: report the most important'
    return None


def _facts(deal, pages, prose):
    """{page number: [fact]} the review checks each prose page against."""
    from .composition import compose

    answers = {p['key']: p.get('answers') or [] for p in compose(deal)['pages'] if p.get('key')}
    facts = {}
    for number, page in prose:
        if page.get('key') == EXECUTIVE:  # the summary repeats the other pages
            found = [f"{p.get('title')}: {p.get('headline') or (p.get('body') or '')[:200]}"
                     for n, p in prose if n != number]
        else:
            found = [_fact_line(f) for f in facts_of(answers.get(page.get('key'), []))]
        facts[number] = [' '.join(f.split())[:FACT_CHARS] for f in found[:MAX_FACTS]]
    return facts


def _fact_line(fact):
    return f"{fact['question']} {fact['answer']}" + (" (management's estimate)" if fact.get('status') else '')


def _shared_facts(deal):
    """Every fact the company gave, short: what a page may say beyond its own facts."""
    from .outline import _buyer_answers

    interview = deal.interviews.order_by('-created_at').first()
    found = facts_of([{'question': q.prompt, 'answer': q.answer} for q in _buyer_answers(interview)], SHARED_CHARS)
    return [f['answer'] for f in found][:SHARED_FACTS]


def _review_request(deal, chunk, facts, figures, research, company, shared=()):
    payload = {'company': company, 'brokerage': deal.organization.name, 'pages': [
        {'page': n, 'title': p.get('title', ''), 'headline': p.get('headline') or p.get('lede', ''),
         'body': readable(p.get('body', '')),
         'facts': facts.get(n, []), **({'snapshot': p['snapshot']} if p.get('snapshot') else {}),
         **({'sources': p['sources_note']} if p.get('sources_note') else {})} for n, p in chunk]}
    if figures:
        payload['figures'] = figures
    if research:
        payload['research'] = research
    if shared:
        payload['companyFacts'] = list(shared)
    return 'Review these CIM pages against their facts.\n' + json.dumps(payload, ensure_ascii=False)


def _writers(deal):
    """The ids of the models that wrote most of the current text: a different model reviews it when one qualifies."""
    from django.db.models import Count

    from operations.models import AiCall

    top = AiCall.objects.filter(deal=deal, succeeded=True, task_type__in=('cim_write', 'cim_write_key', 'cim_revision', FIX_KIND)) \
        .order_by().values('model').annotate(n=Count('id')).order_by('-n').first()
    return (top['model'],) if top else ()


def _identity(cim):
    """[what each page of a version is]: its content and the picture placed on it. Two pages with the same identity look and
    read the same, whatever version they are in."""
    drawn = {'slide', 'design', 'render_file_id'}
    placed = {str(use): (file, sha) for use, file, sha in (tuple(entry)[:3] for entry in cim.images or [])}
    more = [placed.get('logo')] if placed.get('logo') else []

    def pictures(page, number):
        slots = [f'{use}{mark}' for mark in ('', '#2', '#3', '#4') for use in (f"key:{page.get('key')}", f'page:{number}')]
        first, *others = [placed[s] for s in slots if s in placed] or [None]
        return [first, *others, *more]
    return [json.dumps([{k: v for k, v in page.items() if k not in drawn}, *pictures(page, number)], sort_keys=True, default=str)
            for number, page in enumerate(cim.pages, start=1)]


def reviewed_before(cim):
    """{page number: (earlier version, its page number)} of the pages an earlier version already had, unchanged, when it was
    reviewed with the same renderer. Their review still holds: only what a save changed is read again and may be corrected, so
    replacing one picture or revising one page never touches the others."""
    from .pptx_builder import RENDERER_VERSION

    wanted, found = {}, {}
    for number, identity in enumerate(_identity(cim), start=1):
        wanted.setdefault(identity, number)
    for earlier in cim.deal.cim_versions.filter(number__lt=cim.number).order_by('-number')[:12]:
        job = job_for(earlier)
        if job is None or job.status != Job.Status.SUCCEEDED or (job.checkpoint or {}).get('renderer') != RENDERER_VERSION:
            continue
        for number, identity in enumerate(_identity(earlier), start=1):
            if identity in wanted and wanted[identity] not in found:
                found[wanted[identity]] = (earlier, number)
        if len(found) == len(wanted):
            break
    return found


def _carried(before, fresh):
    """What was judged about the unchanged pages when they were last read (by the reviewing models), with a waiver kept. What the
    code checks is checked afresh on every version, so a fault that is gone, a missing picture say, is not carried along."""
    known = {f['message']: f for f in fresh}
    found = []
    for number, (earlier, was) in sorted(before.items()):
        reviewed = job_for(earlier)
        judged = ((reviewed and reviewed.checkpoint) or {}).get('judged')
        for item in earlier.review_items.filter(kind=ReviewItem.Kind.FINDING, category=CATEGORY, page_number=was,
                                                status__in=(ReviewItem.Status.OPEN, ReviewItem.Status.WAIVED)):
            problem, fix = split_message(item.message)
            problem = re.sub(rf'^Page {was}\b', f'Page {number}', problem)
            if problem in known:
                known[problem].setdefault('carried', item)  # made again by a check: only the broker's waiver comes along
            elif judged is None or str(item.id) in judged or item.status == ReviewItem.Status.WAIVED:
                found.append(_finding(item.severity, item.check_type, number, problem, fix=fix, carried=item))
    return found


def _damaged(page, body):
    """Why a changed text would harm its page's layout, or None: words that would be cut, or modules gone below what the
    layout needs (a process of one step)."""
    from .modules import from_text, shortened
    from .writer import LIMITS

    cut = shortened(body)
    if cut:
        return cut
    before, after = from_text(page.get('body') or ''), from_text(body)
    was, now = before['table'], after['table']
    if was and (not now or [c.lower() for c in now['columns']] != [c.lower() for c in was['columns']]):
        return f'keep the table with its columns: {", ".join(was["columns"])}'
    from .writer import empty_cell, label_only

    filled = {(str(r[0]).strip().lower(), c) for r in (was or {}).get('rows') or [] for c, cell in zip(was['columns'], r) if str(cell).strip()}
    gap = empty_cell(now)
    if gap and ((str(gap[0]).strip().lower(), gap[1]) in filled or gap[1] == 'When'):
        return f'keep every cell filled: "{gap[1]}" of "{gap[0]}" is empty'
    lone = label_only(after['paragraphs']) or next((f"{c['title']}:" for k in ('cards', 'steps') for c in after[k] if not c['text'].strip()
                                                   and c not in before[k]), None)  # a line between sections is read as a card with no text
    if lone and lone not in before['paragraphs']:
        return f'"{lone.strip()}" is only a label: attribute inside the sentence instead'
    for name, (least, _most) in LIMITS.get(page.get('template') or '', {}).items():
        if len(after[name]) < min(least, len(before[name])):
            return f'keep at least {min(least, len(before[name]))} {name} (it has {len(after[name])})'
    return None


def page_facts(deal, pages):
    """{page number: [fact]}: what the seller, the research and the approved figures say on each page's topic, for a targeted
    revision."""
    return _facts(deal, None, [(n, p) for n, p in pages if p.get('key') != EXECUTIVE])


def revision_fit(deal, pages, numbers, instruction):
    """A check of a revision's reply: each page still fits its slide, with no internal wording and no figure the company did
    not give (a figure in the broker's own instruction is theirs to add)."""
    from . import images as cim_images
    from .deck import fit_problem

    source, pictured = material(deal, pages) + '\n' + instruction, set(cim_images.placed(deal, pages)['pages'])

    def check(data):
        for entry in data['pages']:
            number, body = entry['page'], entry['body'].strip()
            page = pages[number - 1]
            internal = INTERNAL_RE.search(body)
            if internal and internal.group(0).lower() not in (page.get('body') or '').lower():
                return f'page {number} has internal wording: "{internal.group(0)}"'
            extra = unsupported(body, f'{source}\n{_page_text(page)}')
            if extra:
                return f'page {number} has figures that are not in the facts: {", ".join(extra)}'
            if page.get('template'):
                harm = _damaged(page, body)
                if harm:
                    return f'page {number}: {harm}'
                problem = fit_problem({**page, 'body': body}, number in pictured)
                if problem:
                    return f'page {number}: {problem}'
        return None
    return check


def ai_findings(deal, job, pages, prose):
    """(findings, not_reviewed {page number: reason}) of the AI review, REVIEW_CHUNK pages per call, by a model other than
    the one that wrote most of the pages when there is one."""
    writers = _writers(deal)
    facts = _facts(deal, pages, prose)
    figures, company, shared = key_figures(deal), _company(deal), _shared_facts(deal)
    research = [' '.join(item.statement.split())[:300] for items in _research(deal).values() for item in items][:MAX_RESEARCH]
    chunks = [prose[i:i + REVIEW_CHUNK] for i in range(0, len(prose), REVIEW_CHUNK)]
    findings, skipped, stopped = [], {}, None
    for done, chunk in enumerate(chunks):
        numbers = {n for n, _ in chunk}
        if stopped:
            skipped.update({n: stopped for n in numbers})
            continue
        _progress(job, step='reviewing', done=done, total=len(chunks))
        prompt = _review_request(deal, chunk, facts, figures, research, company, shared)
        try:
            text = ai_complete(KIND, prompt, system=REVIEW_SYSTEM, deal=deal, job=job, agent='editor',
                               confidential=True, avoid=writers,
                               validate=lambda reply, allowed=numbers: review_problem(reply, allowed))
        except AiRejected as exc:  # this chunk's replies could not be used: the others are still reviewed
            skipped.update({n: f'its replies could not be used ({_reason(exc)})' for n in numbers})
            continue
        except AiBlocked as exc:  # the AI cannot run now: the remaining pages are not reviewed
            stopped = f'the AI could not run ({_reason(exc)})'
            skipped.update({n: stopped for n in numbers})
            continue
        titles, by_page = dict(chunk), {}
        for entry in extract_json(text)['findings']:
            by_page.setdefault(entry['page'], []).append(entry)
        for number, entries in sorted(by_page.items()):  # one finding per page keeps the QA list short
            severity = 'major' if any(e['severity'] == 'major' for e in entries) else 'minor'
            problem = _clip(' '.join(' '.join(e['problem'].split()) for e in entries), PROBLEM_CHARS)
            findings.append(_finding(
                severity, 'editorial', number, f"Page {number} ({titles[number].get('title') or 'untitled'}): {problem}",
                fix=' '.join(' '.join(e['fix'].split()) for e in entries), ai=True))
    return findings, skipped


def _page_images(cim):
    """[(page number, title, PNG bytes)] of the version's rendered pages."""
    from deals.models import StoredFile
    from deals.storage import file_path

    ids = {page.get('render_file_id') for page in cim.pages if page.get('render_file_id')}
    files = {str(f.id): f for f in StoredFile.objects.filter(id__in=ids)}
    found, seen = [], set()
    for number, page in enumerate(cim.pages, start=1):
        stored = files.get(page.get('render_file_id') or '')
        if page.get('section') == APPENDIX:  # the seller's own answers in one running layout: nothing to compose
            continue
        if stored is not None and page.get('slide', number) not in seen:
            seen.add(page.get('slide', number))
            found.append((number, page.get('title') or 'untitled', file_path(stored).read_bytes()))
    return found


def image_findings(deal, job, cim, skip=()):
    """(findings, {state, note}) of the AI's look at the rendered page images. state: off (no rendered pages), done,
    partial (some replies could not be used) or skipped (no vision model, or the AI could not run)."""
    if not any(page.get('render_file_id') for page in cim.pages):
        return [], {'state': 'off', 'note': ''}
    if not vision_available(IMAGE_KIND):
        return [], {'state': 'skipped', 'note': NO_VISION}
    pages = [entry for entry in _page_images(cim) if entry[0] not in skip]
    chunks = [pages[i:i + IMAGES_PER_CALL] for i in range(0, len(pages), IMAGES_PER_CALL)]
    findings, unread, reasons = [], [], []
    for done, chunk in enumerate(chunks):
        _progress(job, step='images', done=done, total=len(chunks))
        titles = {number: title for number, title, _image in chunk}
        prompt = 'The images, in order, are these pages:\n' + '\n'.join(f'Page {n}: {t}' for n, t in titles.items())
        try:
            text = ai_complete(IMAGE_KIND, prompt, system=IMAGE_SYSTEM, deal=deal, job=job, agent='editor',
                               confidential=True, images=[image for _n, _t, image in chunk],
                               validate=lambda reply, allowed=set(titles): review_problem(reply, allowed))
        except AiRejected as exc:  # this chunk's replies could not be used: the others are still looked at
            unread += list(titles)
            reasons.append(f'its replies could not be used ({_reason(exc)})')
            continue
        except AiBlocked as exc:  # the AI cannot run now: the remaining pages are not looked at
            if not done:
                return [], {'state': 'skipped', 'note': f'Image review not run: the AI could not look at the images '
                                                         f'({_reason(exc)}).'}
            unread += [number for rest in chunks[done:] for number, _title, _image in rest]
            reasons.append(f'the AI could not run ({_reason(exc)})')
            break
        by_page = {}
        for entry in extract_json(text)['findings']:
            by_page.setdefault(entry['page'], []).append(entry)
        for number, entries in sorted(by_page.items()):
            severity = 'major' if any(e['severity'] == 'major' for e in entries) else 'minor'
            problem = _clip(' '.join(' '.join(e['problem'].split()) for e in entries), PROBLEM_CHARS)
            findings.append(_finding(severity, 'visual', number, f'Page {number} ({titles[number]}): {problem}',
                                     fix=' '.join(' '.join(e['fix'].split()) for e in entries)))
    if unread:
        listed = ', '.join(str(n) for n in sorted(unread))
        return findings, {'state': 'partial', 'note': f'Image review incomplete: page{"s" if len(unread) > 1 else ""} '
                                                      f'{listed} not looked at; {"; ".join(dict.fromkeys(reasons))}.'}
    return findings, {'state': 'done', 'note': ''}


def _clip(text, limit):
    """At most `limit` characters, cut at a word, with "…" when shortened."""
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(' ', 1)[0].rstrip(' ,;:—–-') + '…'


def _not_reviewed(pages, skipped):
    if not skipped:
        return []
    names = ', '.join(f"page {n} ({pages[n - 1].get('title') or 'untitled'})" for n in sorted(skipped))
    reasons = '; '.join(dict.fromkeys(skipped[n] for n in sorted(skipped)))
    one = len(skipped) == 1
    return [_finding('major', 'editorial', next(iter(skipped)) if one else None,
                     f"The Principal Editor's AI review did not run for {names}: {reasons}. Read "
                     f'{"this page" if one else "these pages"} yourself and waive this finding with a reason, or save '
                     'the pages again to run the review again.')]


# ---- corrections ---------------------------------------------------------------------------------

def fix_problem(text, requested, source, pictured):
    """Why the corrections cannot be used, or None. `requested` is {page number: {page, fixes, remove}}."""
    from .deck import fit_problem

    try:
        data = extract_json(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, dict) or not isinstance(data.get('pages'), list) or not data['pages']:
        return 'expected {"pages": [{"page": n, "headline": "...", "body": "..."}]}'
    seen = set()
    for entry in data['pages']:
        if not isinstance(entry, dict) or not isinstance(entry.get('body'), str):
            return 'each page must be {"page": n, "headline": "...", "body": "..."}'
        number = entry.get('page')
        if number not in requested or number in seen:
            return f'page {number} was not asked for, or is given twice'
        seen.add(number)
        page = requested[number]['page']
        body = entry['body'].strip()
        if not body:
            return f'page {number} is empty'
        headline = ''
        if page.get('headline'):
            headline = _tidy(entry.get('headline') or '')
            if not headline or len(headline) > MAX_HEADLINE:
                return f'page {number} needs a headline of at most {MAX_HEADLINE} characters'
        opening = re.match(r'(.{2,80}?) presents ', page.get('body') or '')
        if page.get('key') == EXECUTIVE and opening and not body.startswith(f'{opening.group(1)} presents '):
            return f'page {number} must still open with "{opening.group(1)} presents"'
        whole = f'{headline}\n{body}'
        internal = INTERNAL_RE.search(whole) or PLACEHOLDER_RE.search(whole)
        if internal:
            return f'page {number} has internal or placeholder wording: "{internal.group(0)}"'
        left = [token for token in requested[number]['remove'] if token in whole]
        if left:
            return f'page {number} still has {", ".join(left)}, which had to be removed'
        extra = unsupported(whole, f'{source}\n{_page_text(page)}')
        if extra:
            return f'page {number} has figures that are not in the facts: {", ".join(extra)}'
        if page.get('template'):  # a composed page: its modules must still fit (the slide builder's measure)
            harm = _damaged(page, body)
            if harm:
                return f'page {number}: {harm}'
        problem = fit_problem({**page, 'headline': headline, 'body': body}, number in pictured)
        if problem:
            return f'page {number}: {problem} ({len(body.split())} words)'
    return None


def corrected_pages(deal, job, pages, targets, source):
    """{page number: (headline, body)} the AI corrected, REVIEW_CHUNK pages per call; pages whose corrections could
    not be used are left out."""
    from . import images as cim_images

    pictured = set(cim_images.placed(deal, pages)['pages'])
    numbers = sorted(targets)
    changes = {}
    for start in range(0, len(numbers), REVIEW_CHUNK):
        chunk = {n: targets[n] for n in numbers[start:start + REVIEW_CHUNK]}
        payload = {'pages': [{'page': n, 'title': t['page'].get('title', ''), 'headline': t['page'].get('headline', ''),
                              'body': t['page'].get('body', ''), 'fixes': t['fixes'], 'remove': t['remove']}
                             for n, t in chunk.items()]}
        prompt = 'Apply these fixes to the CIM pages.\n' + json.dumps(payload, ensure_ascii=False)
        try:
            text = ai_complete(FIX_KIND, prompt, system=FIX_SYSTEM, deal=deal, job=job, agent='editor', confidential=True,
                               validate=lambda reply, asked=chunk: fix_problem(reply, asked, source, pictured))
        except AiBlocked:  # also AiRejected: these pages keep their findings for the broker
            continue
        for entry in extract_json(text)['pages']:
            page = chunk[entry['page']]['page']
            headline = _tidy(entry.get('headline') or '') if page.get('headline') else page.get('headline', '')
            changes[entry['page']] = (headline, entry['body'].strip())
    return changes


def _correct(deal, job, cim, findings, round_):
    """The next version with the flagged prose pages corrected, or None when nothing could be corrected or the
    version is no longer the latest. Corrected findings are marked fixed."""
    from .cim import latest, save_pages

    prose = dict(prose_pages(cim.pages))
    targets = {}
    for finding in findings:
        number = finding['page']
        if finding['severity'] not in ('critical', 'major') or not finding.get('fix') or number not in prose:
            continue
        if not (finding.get('ai') or finding.get('remove') or finding.get('layout') or finding['check'] == 'editorial'):
            continue
        target = targets.setdefault(number, {'page': prose[number], 'fixes': [], 'remove': [], 'items': []})
        target['fixes'].append(finding['fix'])
        target['remove'] += [t for t in finding.get('remove') or [] if t not in target['remove']]
        target['items'].append(finding['item'])
    if not targets:
        return None
    _progress(job, step='correcting', pages=sorted(targets))
    source = material(deal, cim.pages)
    changes = corrected_pages(deal, job, cim.pages, targets, source)
    pages = [dict(p) for p in cim.pages]
    changed = []
    for number, (headline, body) in changes.items():
        page = pages[number - 1]
        if body == (page.get('body') or '') and headline == (page.get('headline') or ''):
            continue
        page['body'] = body
        if page.get('points'):  # a numbered points page keeps its points in step with the corrected text
            from .writer import points_from_body

            page['points'] = points_from_body(body) or page['points']
        if page.get('headline'):
            page['headline'] = headline
        changed.append(number)
    if not changed:
        return None
    with transaction.atomic():
        current = CimVersion.objects.select_for_update().get(id=cim.id)
        if current.status != CimVersion.Status.QA or latest(deal).id != cim.id:
            return None
        ReviewItem.objects.filter(id__in=[item for n in changed for item in targets[n]['items']]).update(
            status=ReviewItem.Status.FIXED)
        new = save_pages(deal, pages, None, notes=f'Principal Editor: correction round {round_ + 1}',
                         editor_round=round_ + 1)
    return (new, changed) if new.id != cim.id else None


# ---- the job -------------------------------------------------------------------------------------

def _progress(job, **changes):
    job.checkpoint = {**job.checkpoint, **changes}
    Job.objects.filter(id=job.id).update(checkpoint=job.checkpoint, updated_at=timezone.now())


def _message(finding):
    return finding['message'] + (f"\nSuggested fix: {finding['fix']}" if finding.get('fix') else '')


def split_message(message):
    """(problem, suggested fix) of a finding's message."""
    problem, _, fix = (message or '').partition('\nSuggested fix: ')
    return problem, fix


def _record(deal, cim, findings):
    for finding in findings:
        item = ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.FINDING, check_type=finding['check'],
                                         severity=finding['severity'], page_number=finding['page'],
                                         message=_message(finding)[:4000], category=CATEGORY)
        old = finding.get('carried')
        if old is not None and old.status == ReviewItem.Status.WAIVED:  # the broker's decision on an unchanged page stands
            item.status, item.waived_by, item.waiver_reason = old.status, old.waived_by, old.waiver_reason
            item.save(update_fields=['status', 'waived_by', 'waiver_reason', 'updated_at'])
        finding['item'] = item.id


def _counts(cim):
    open_ = cim.review_items.filter(kind=ReviewItem.Kind.FINDING, status=ReviewItem.Status.OPEN)
    return {severity: open_.filter(severity=severity).count() for severity in ('critical', 'major', 'minor')}


def _slides(cim):
    render = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first()
    return (render.checkpoint or {}).get('slideInfo') if render else None


@handler(KIND)
def review(job):
    cim = CimVersion.objects.select_related('deal', 'pdf_file').get(id=job.checkpoint['cim_id'])
    if cim.status != CimVersion.Status.QA:
        return {**job.checkpoint, 'skipped': f'version {cim.number} is {cim.status}'}
    deal, round_ = cim.deal, job.checkpoint.get('round', 0)
    # A run that is retried starts again from its own findings.
    cim.review_items.filter(kind=ReviewItem.Kind.FINDING, category=CATEGORY, status=ReviewItem.Status.OPEN).delete()
    _progress(job, step='checking', done=0, total=0)
    findings = []
    slides = _slides(cim)
    if cim.pdf_file_id and slides is not None:
        from deals.storage import file_path

        try:
            pptx = file_path(cim.pptx_file).read_bytes() if cim.pptx_file_id else None
            pdf = file_path(cim.pdf_file).read_bytes()
            findings += rendered_findings(pdf, slides, cim.pages, pptx)
            from . import deck_qa

            told = {(f['page'], f['check']) for f in findings if f['page'] and ('nearly empty' in f['message'] or 'room for more' in f['message'])}
            findings += [f for f in deck_qa.findings(cim, slides, pdf, pptx) if not ('large empty area' in f['message'] and (f['page'], f['check']) in told)]
        except Exception as exc:  # noqa: BLE001 - an unreadable PDF is a finding, not a stuck version
            findings.append(_finding('major', 'visual', None, f'The Principal Editor could not read the rendered PDF '
                                                               f'({type(exc).__name__}). Check the slides yourself.'))
    from .pptx_builder import RENDERER_VERSION

    before = reviewed_before(cim)
    same = set(before)
    _progress(job, renderer=RENDERER_VERSION, kept=len(same))
    pictured, images = image_findings(deal, job, cim, same)
    findings += pictured
    _progress(job, images=images)
    from .visual_qa import repeated_sentences

    findings += figure_findings(deal, cim.pages) + repeated_sentences(cim.pages)
    prose = prose_pages(cim.pages)
    again = [(n, p) for n, p in prose if n not in same]
    found, skipped = ai_findings(deal, job, cim.pages, again) if again else ([], {})
    carried = _carried(before, findings)
    findings += carried + found + _not_reviewed(cim.pages, skipped)
    _record(deal, cim, findings)
    judged = [str(f['item']) for f in [*pictured, *carried, *found]]
    corrected = None
    if round_ < MAX_ROUNDS:
        corrected = _correct(deal, job, cim, [f for f in findings if f['page'] not in same], round_)
    result = {**job.checkpoint, 'judged': judged, 'step': 'done', 'round': round_, 'found': len(findings), 'reviewed': len(prose) - len(skipped)}
    if corrected:
        new, pages = corrected
        return {**result, 'corrected': pages, 'newVersion': new.number}
    # The quality report and source list are attached before the version is ready, so whoever reads it as ready (the
    # CIM page, a download) finds them (D101).
    quality = _quality(cim)
    if quality:
        _progress(job, **quality)
    with transaction.atomic():
        current = CimVersion.objects.select_for_update().get(id=cim.id)
        if current.status == CimVersion.Status.QA:
            current.status = CimVersion.Status.READY
            current.save(update_fields=['status', 'updated_at'])
            _tell_ready(current)
    return {**result, 'counts': _counts(cim), **quality}


def _quality(cim):
    """The version's source manifest and quality report ({'quality': {files, meta}}); a problem writing them is logged and
    never holds the version back."""
    from .quality_report import write

    try:
        with transaction.atomic():
            return {'quality': write(cim)}
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).exception('The quality report of CIM %s was not written', cim.id)
        return {}


def _tell_ready(cim):
    """An audit event when a version is ready for the broker; operations.notifications tells the broker in the app."""
    from operations.models import AuditEvent

    deal = cim.deal
    AuditEvent.objects.create(actor=None, organization=deal.organization, deal=deal, action='cim.ready_for_review',
                              object_type='cim', object_id=str(cim.id),
                              data={'version': cim.number, 'counts': _counts(cim)})


def start(cim, round_=0):
    """Queue the review of a rendered version (it runs at once in inline mode)."""
    job, created = create_job(kind=KIND, idempotency_key=f'cim-editor:{cim.id}', deal=cim.deal)
    if created:
        job.checkpoint = {'cim_id': str(cim.id), 'round': round_, 'step': 'queued'}
        job.save(update_fields=['checkpoint', 'updated_at'])
    if job.status == Job.Status.QUEUED:
        enqueue(job)
    return job


def job_for(cim):
    return Job.objects.filter(idempotency_key=f'cim-editor:{cim.id}').first() if cim else None


def editor_state(deal):
    """What the CIM page shows about the Principal Editor for the latest version: {state, step, done, total, round,
    maxRounds, version, counts, message, startedAt, finishedAt}. state: waiting (step 'rendering': the version's slides
    are being rendered; the review follows, so the page keeps showing progress between a correction and its review),
    off (not started: the render failed, or the version was built before the editor existed), queued, running, done,
    blocked or failed."""
    cim = deal.cim_versions.order_by('-number').first()
    job = job_for(cim)
    checkpoint = (job.checkpoint or {}) if job else {}
    state = {Job.Status.SUCCEEDED: 'done'}.get(job.status, job.status) if job else 'off'
    render = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first() if cim and not job else None
    round_ = checkpoint.get('round', (render.checkpoint or {}).get('editorRound', 0) if render else 0)
    if render is not None and render.status in (Job.Status.QUEUED, Job.Status.RUNNING):
        state, checkpoint = 'waiting', {'step': 'rendering'}
    return {'state': state, 'step': checkpoint.get('step', ''), 'done': checkpoint.get('done', 0),
            'total': checkpoint.get('total', 0), 'round': round_, 'maxRounds': MAX_ROUNDS,
            'version': cim.number if cim else None, 'counts': _counts(cim) if cim else {'critical': 0, 'major': 0, 'minor': 0},
            'message': (job.error or '') if job else '',
            'images': checkpoint.get('images') or {'state': 'off', 'note': ''},
            'startedAt': job.created_at.isoformat() if job else None,
            'finishedAt': job.finished_at.isoformat() if job and job.finished_at else None}
