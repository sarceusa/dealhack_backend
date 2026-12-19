"""The CIM outline (Track B3): the house structure of the brand's offering memorandums, deeper where the data is.

Sections, in order (the deck puts a divider before each one and lists them on the contents slide):

* Executive Summary: the deal summary from the broker intake, Investment Highlights (when the seller described
  them), the Financial Summary (key figures and a chart, from the approved financial review);
* Company Overview: one page per topic the seller's confirmed answers cover (business, products, customers,
  marketing, operations, suppliers, technology, IP, legal, and the business type's own topics), each answer on the
  one topic it fits best; two or more optional topics with little to say share one "Further Business Details" page;
* Financial Overview: the Profit & Loss Summary and the SDE Worksheet (approved financial review);
* Growth & Transition: growth opportunities, the reason for sale, and the closing Summary (code name, key figures);
* Appendix: the Seller Interview, one page per interview section, every answer the seller confirmed or wrote,
  table and chart answers as tables.

A page is included only when its data exists: a topic with no confirmed or seller-written answer is left out and
listed with the reason, never drafted as a placeholder. The cover, Important Notice, contents, dividers and About Us
are not pages: the slide builder adds them from the brand and these sections. Nothing here is written by an AI; the
narrative pages are drafts that the AI writer (collateral.writer) rewrites, each from the answers listed with it.
"""
import json

from deals.financials import review_rows
from interviews.blocks import answerable, tabular

from .blocks import MAX_BLOCKS, MAX_QA
from .composition import INDUSTRY, OPTIONAL, REQUIRED, _article, _bullets, _money, _summary_body, buyer_ready, page_key
from .financial_pages import CLOSING, PROFIT_LOSS, SUMMARY, TITLES, WORKSHEET, approved_review, build_pages

EXECUTIVE, COMPANY, FINANCIAL, GROWTH, APPENDIX = (
    'Executive Summary', 'Company Overview', 'Financial Overview', 'Growth & Transition', 'Appendix')
SECTIONS = (EXECUTIVE, COMPANY, FINANCIAL, GROWTH, APPENDIX)
APPENDIX_TITLE = 'Seller Interview — {}'
MAX_TABLE_ROWS, MAX_COLUMNS = 60, 10

KEYWORDS = dict(REQUIRED + OPTIONAL)
HIGHLIGHTS = ('Investment Highlights', ('highlight', 'strength', 'advantage', 'unique', 'why buy', 'differentiat', 'moat'))
# (title, kind) of the narrative pages of each section, in order; the business type adds its own topics.
COMPANY_TOPICS = [('Business Overview', 'required'), ('Products & Services', 'required'), ('Customers & Market', 'required'),
                  ('Marketing & Traffic', 'optional'), ('Operations & Team', 'required'), ('Suppliers & Inventory', 'optional'),
                  ('Technology & Platforms', 'optional'), ('Intellectual Property', 'optional'), ('Legal & Compliance', 'optional')]
GROWTH_TOPICS = [('Growth Opportunities', 'required'), ('Reason for Sale & Transition', 'required')]
LABELS = {'required': 'Required page', 'optional': 'Optional page', 'industry': 'Industry page'}
# Optional and industry topics with fewer words of answers than this are "thin": two or more of them share one page
# instead of a few lines each on a full slide. Required topics always keep their own page.
THIN_WORDS = 60
MERGED = 'Further Business Details'


def _plural(count, word):
    return f'{count} {word}{"" if count == 1 else "s"}'


def _buyer_answers(interview):
    """Buyer-ready answered questions in interview order (notes, pictures and suggestions left out)."""
    if interview is None:
        return []
    found = []
    for q in interview.questions.order_by('section_position', 'position'):
        if answerable(q.kind) and (q.answer or '').strip() and buyer_ready(q):
            found.append(q)
    return found


def _prose(questions):
    """The rows _assign and composition._bullets read: prose answers only (a table or chart answer is JSON rows)."""
    return [{'prompt': q.prompt, 'section': q.section_title, 'answer': q.answer.strip(), 'confirmed': q.answer_state == 'confirmed'}
            for q in questions if not tabular(q.kind)]


def _score(row, keywords):
    """How well an answer fits a topic: the letters of the topic's keywords found in the question, three times over,
    plus those found in the name of its interview section (a longer keyword is a more specific match)."""
    prompt, section = row['prompt'].lower(), (row['section'] or '').lower()
    return sum(3 * len(k) for k in keywords if k in prompt) + sum(len(k) for k in keywords if k in section)


def _assign(rows, topics):
    """{title: [rows]}: each answer on the one topic it fits best (a tie goes to the earlier topic), so no answer is
    repeated on two pages. An answer that fits no topic stays in the appendix only."""
    found = {title: [] for title, _ in topics}
    for row in rows:
        best, top = None, 0
        for title, keywords in topics:
            score = _score(row, keywords)
            if score > top:
                best, top = title, score
        if best:
            found[best].append(row)
    return found


def _topic_page(title, kind, found, section, industry=''):
    label = LABELS[kind]
    where = f' for {industry} businesses' if kind == 'industry' and industry else ''
    if not found:
        return None, {'title': title, 'kind': kind, 'reason': f'{label}: left out because no confirmed or seller-written '
                                                               f'interview answer covers this topic yet{where}.'}
    # 'answers' (the question and answer pairs the page is drafted from) is what the AI writer writes the page from;
    # it is not a page field and never stored (cim.draft_pages).
    return {'key': page_key(title), 'title': title, 'section': section, 'layout': 'text', 'body': _bullets(found),
            'kind': kind, 'sources': len(found), 'answers': [{'question': r['prompt'], 'answer': r['answer']} for r in found],
            'reason': f'{label}: drafted from {_plural(len(found), "confirmed interview answer")}{where}.'}, None


def _thin(page):
    return page['kind'] in ('optional', 'industry') and sum(len(a['answer'].split()) for a in page['answers']) < THIN_WORDS


def _merge_thin(pages):
    """The Company Overview's topic pages with two or more thin optional/industry topics merged into one "Further
    Business Details" page, where the first of them was."""
    thin = [page for page in pages if _thin(page)]
    if len(thin) < 2:
        return pages
    answers = [a for page in thin for a in page['answers']]
    titles = ', '.join(page['title'] for page in thin)
    merged = {'key': page_key(MERGED), 'title': MERGED, 'section': COMPANY, 'layout': 'text',
              'body': _bullets([{'prompt': a['question'], 'answer': a['answer']} for a in answers]), 'kind': 'optional',
              'sources': len(answers), 'answers': answers,
              'reason': f'Optional page: {titles} each had little to say (under {THIN_WORDS} words of answers), so they '
                        f'share one page, drafted from {_plural(len(answers), "confirmed interview answer")}.'}
    first = pages.index(thin[0])
    kept = [page for page in pages if page not in thin]
    return kept[:first] + [merged] + kept[first:]


def _financial(deal):
    """{key: page} built from the approved review, plus what was left out."""
    review = approved_review(deal)
    built = {page['key']: page for page in build_pages(review)}
    excluded = []
    if not built:
        built[SUMMARY] = {'key': SUMMARY, 'title': TITLES[SUMMARY], 'layout': 'kpis', 'body': '', 'kind': 'required',
                          'sources': 0, 'reason': 'Required: the figures are added from the financial review once it is approved.'}
        excluded.append({'title': TITLES[CLOSING], 'kind': 'required',
                         'reason': 'Left out until the financial review is approved: the closing summary repeats the key '
                                   'figures beside the code name.'})
        return built, excluded
    periods = len(review_rows(review))
    reasons = {SUMMARY: f'Required: key figures and a chart of {_plural(periods, "period")} from the approved financial review.',
               PROFIT_LOSS: 'Required: every period of the approved financial review, with margins.',
               WORKSHEET: 'Included because the approved financial review has add-backs or SDE components to show.',
               CLOSING: 'Required: the closing summary, with the code name and the key figures of the approved review.'}
    for key, page in built.items():
        page.update(kind='optional' if key == WORKSHEET else 'required', sources=periods, reason=reasons[key])
    if WORKSHEET not in built:
        excluded.append({'title': TITLES[WORKSHEET], 'kind': 'optional',
                         'reason': 'Optional page: left out because the approved financial review has no add-backs or SDE '
                                   'components.'})
    return built, excluded


def snapshot_rows(deal):
    """The Executive Summary's company snapshot rows the code knows ([label, value]): the business type, the website,
    the approved review's key figures and the price. The AI writer adds facts from the interview in front of them."""
    rows = []
    if (deal.industry or '').strip() and deal.industry.strip().lower() != 'other':
        rows.append(['Business type', deal.industry.strip()])
    if deal.website:
        rows.append(['Website', deal.website])
    review = approved_review(deal)
    if review is not None:
        from .financial_pages import _periods, _tiles

        periods, addbacks = _periods(review)
        if periods:
            for tile in _tiles(review, periods, addbacks)[:3]:
                rows.append([f"{tile['label']} ({tile['note']})" if tile.get('note') else tile['label'], tile['value']])
    if deal.price_type == 'open':
        rows.append(['Asking price', 'Open to offers'])
    elif deal.asking_price:
        rows.append(['Asking price', _money(deal.asking_price)])
    return rows


MARKET_TOPICS = ('industry', 'market')


def _market_page(deal):
    """Industry & Market, from the broker's verified research on the industry and the market, with its sources
    footnoted. None without such research."""
    from .composition import sources_note

    items = list(deal.research_items.filter(verified_at__isnull=False, topic__in=MARKET_TOPICS).order_by('created_at'))
    if not items:
        return None
    return {'key': 'industry-market', 'title': 'Industry & Market', 'section': COMPANY, 'layout': 'text',
            'body': '\n'.join(f'• {" ".join(item.statement.split())}' for item in items), 'kind': 'optional',
            'sources': len(items), 'answers': [], 'sources_note': sources_note(items),
            'reason': f'Optional page: the industry and market, from {_plural(len(items), "verified research finding")}.'}


def _closing_body(deal):
    lead = f'{deal.code_name}: ' if deal.code_name else ''
    known = (deal.industry or '').strip() and deal.industry.strip().lower() != 'other'
    text = f'{lead}{deal.company_name}' + (f' is {_article(deal.industry)} {deal.industry} business.' if known else '.')
    if deal.price_type == 'open':
        text += ' Price: open to offers.'
    elif deal.asking_price:
        text += f' Asking price: {_money(deal.asking_price)}.'
    return text + " Key figures from the company's financial statements."


# ---- appendix ------------------------------------------------------------------------------------

def _table_blocks(question):
    """A table or chart answer as table blocks (at most MAX_TABLE_ROWS rows each)."""
    try:
        raw = json.loads(question.answer or '[]')
    except ValueError:
        return []
    rows = [[str(c if c is not None else '').strip()[:200] for c in row] for row in raw if isinstance(row, list)]
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    columns = [str(c or '').strip()[:80] for c in (question.columns or [])][:MAX_COLUMNS]
    if not columns:
        columns = [f'Column {n}' for n in range(1, min(max(len(r) for r in rows), MAX_COLUMNS) + 1)]
    columns = [c or f'Column {n}' for n, c in enumerate(columns, start=1)]
    rows = [(row + [''] * len(columns))[:len(columns)] for row in rows]
    title = ' '.join(question.prompt.split())[:180]
    return [{'type': 'table', 'source': 'interview', 'title': title if not start else f'{title} (continued)',
             'columns': columns, 'rows': rows[start:start + MAX_TABLE_ROWS]} for start in range(0, len(rows), MAX_TABLE_ROWS)]


def _section_blocks(questions):
    """The section's answers in interview order: prose answers grouped into question/answer blocks, each table or
    chart answer a table where it falls."""
    blocks, pairs = [], []

    def flush():
        if pairs:
            blocks.append({'type': 'qa', 'source': 'interview', 'items': list(pairs)})
            pairs.clear()

    for q in questions:
        if tabular(q.kind):
            flush()
            blocks += _table_blocks(q)
            continue
        pairs.append({'question': ' '.join(q.prompt.split())[:500], 'answer': q.answer.strip()[:5000]})
        if len(pairs) == MAX_QA:
            flush()
    flush()
    return blocks


def _appendix(questions):
    sections = {}
    for q in questions:
        sections.setdefault(' '.join((q.section_title or '').split()) or 'Interview', []).append(q)
    pages, keys = [], set()
    for section, found in sections.items():
        blocks = _section_blocks(found)
        if not blocks:
            continue
        base = ('qa-' + page_key(section))[:56].strip('-') or 'qa'
        key, n = base, 2
        while key in keys:
            key, n = f'{base}-{n}', n + 1
        for part, start in enumerate(range(0, len(blocks), MAX_BLOCKS)):
            page_key_ = key if not part else f'{key}-p{part + 1}'
            keys.add(page_key_)
            title = APPENDIX_TITLE.format(section) + (' (continued)' if part else '')
            pages.append({'key': page_key_, 'title': title[:200], 'section': APPENDIX, 'layout': 'qa', 'body': '',
                          'blocks': blocks[start:start + MAX_BLOCKS], 'kind': 'appendix', 'sources': len(found),
                          'reason': f'Appendix: {_plural(len(found), "answer")} the seller confirmed or wrote in the '
                                    f'"{section}" section of the interview.'})
    return pages


# ---- the outline ---------------------------------------------------------------------------------

def build(deal):
    """{'pages': [{key, title, section, layout, body, blocks?, kind, reason, sources}], 'excluded': [{title, kind,
    reason}]}"""
    interview = deal.interviews.order_by('-created_at').first()
    answers = _buyer_answers(interview)
    rows = _prose(answers)
    financial, excluded = _financial(deal)
    pages = [{'key': 'executive-summary', 'title': 'Executive Summary', 'section': EXECUTIVE, 'layout': 'text',
              'body': _summary_body(deal), 'kind': 'required', 'sources': 1,
              'reason': 'Required: every CIM opens with the deal summary (from the broker intake), beside the company '
                        'snapshot.'}]
    snapshot = snapshot_rows(deal)
    if snapshot:
        pages[0]['snapshot'] = snapshot

    def add(page, left_out, into=pages):
        if page:
            into.append(page)
        else:
            excluded.append(left_out)

    industry = INDUSTRY.get(deal.industry, [])
    found = _assign(rows, [HIGHLIGHTS] + [(t, KEYWORDS[t]) for t, _ in COMPANY_TOPICS] + industry
                    + [(t, KEYWORDS[t]) for t, _ in GROWTH_TOPICS])
    add(*_topic_page(HIGHLIGHTS[0], 'optional', found[HIGHLIGHTS[0]], EXECUTIVE))
    pages.append({**financial[SUMMARY], 'section': EXECUTIVE})
    company = []
    for title, kind in COMPANY_TOPICS:
        add(*_topic_page(title, kind, found[title], COMPANY), into=company)
    for title, _ in industry:
        add(*_topic_page(title, 'industry', found[title], COMPANY, deal.industry), into=company)
    pages += _merge_thin(company)
    market = _market_page(deal)
    if market:
        pages.append(market)
    for key in (PROFIT_LOSS, WORKSHEET):
        if key in financial:
            pages.append({**financial[key], 'section': FINANCIAL})
    for title, kind in GROWTH_TOPICS:
        add(*_topic_page(title, kind, found[title], GROWTH))
    if CLOSING in financial:
        pages.append({**financial[CLOSING], 'section': GROWTH, 'body': _closing_body(deal)})
    pages += _appendix(answers)
    return {'pages': pages, 'excluded': excluded}
