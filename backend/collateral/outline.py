"""The CIM outline (Track B3): the house structure of the brand's offering memorandums, deeper where the data is.

Sections, in order (the deck puts a divider before each one and lists them on the contents slide):

* Executive Summary: the deal summary from the broker intake, Investment Highlights (the seller's own reasons, with
  the strongest facts of the other topics), the Financial Summary (key figures and a chart, from the approved financial
  review);
* Company Overview: one page per topic the seller's confirmed answers cover (business, products, customers,
  marketing, operations, suppliers, technology, IP, legal, and the business type's own topics), each answer on the
  one topic it fits best; two or more optional topics with little to say share one "Further Business Details" page;
* Financial Overview: Revenue & Margin Trends, the Profit & Loss Summary, the Earnings Bridge and the SDE Worksheet
  (approved financial review);
* Growth & Transition: growth opportunities, the reason for sale, and a closing Summary only when no numbers page
  repeats its figures (the brand's contact page closes the deck);
* Appendix: the Seller Interview, one page per interview section, every answer the seller confirmed or wrote,
  table and chart answers as tables.

A page is included only when its data exists: a topic with no confirmed or seller-written answer is left out and
listed with the reason, never drafted as a placeholder. The cover, Important Notice, contents, dividers and About Us
are not pages: the slide builder adds them from the brand and these sections. Nothing here is written by an AI; the
narrative pages are drafts that the AI writer (collateral.writer) rewrites, each from the answers listed with it.
"""
import json
import re

from deals.financials import review_rows
from interviews.blocks import answerable, tabular

from .blocks import MAX_BLOCKS, MAX_QA
from .composition import INDUSTRY, OPTIONAL, REQUIRED, _article, _bullets, _money, _summary_body, buyer_ready, page_key
from .facts import demo_labelled, facts_of, without_label
from .financial_pages import BRIDGE, CLOSING, PROFIT_LOSS, SUMMARY, TITLES, TRENDS, WORKING, WORKSHEET, approved_review, build_pages

EXECUTIVE, COMPANY, FINANCIAL, GROWTH, APPENDIX = (
    'Executive Summary', 'Company Overview', 'Financial Overview', 'Growth & Transition', 'Appendix')
SECTIONS = (EXECUTIVE, COMPANY, FINANCIAL, GROWTH, APPENDIX)
APPENDIX_TITLE = 'Seller Interview — {}'
MAX_TABLE_ROWS, MAX_COLUMNS = 60, 10

KEYWORDS = dict(REQUIRED + OPTIONAL)
MIN_HIGHLIGHT_WORDS = 60  # fewer facts than this cannot fill five reasons to invest
HIGHLIGHTS = ('Investment Highlights', ('highlight', 'strength', 'advantage', 'unique', 'why buy', 'differentiat', 'moat'))
# (title, kind) of the narrative pages of each section, in order; the business type adds its own topics.
COMPANY_TOPICS = [('Business Overview', 'required'), ('Products & Services', 'required'), ('Customers & Market', 'required'),
                  ('Marketing & Traffic', 'optional'), ('Operations & Team', 'required'), ('Suppliers & Inventory', 'optional'),
                  ('Technology & Platforms', 'optional'), ('Intellectual Property', 'optional'), ('Legal & Compliance', 'optional')]
GROWTH_TOPICS = [('Growth Opportunities', 'required'), ('Reason for Sale & Transition', 'required')]
LABELS = {'required': 'Required page', 'optional': 'Optional page', 'industry': 'Industry page'}
# Optional and industry topics with fewer words of answers than this are "thin": two or more of them share one page
# instead of a few lines each on a full slide. A required topic keeps its own page unless a line is all there is.
THIN_WORDS, THIN_REQUIRED_WORDS, THIN_CLOSING_WORDS = 60, 20, 45
MERGED = 'Further Business Details'
# A required topic with more to say than one composed page holds is split in two (D85): the second page's title (the
# company's name in {company}) and the focus the writer gives it. Its key is the first page's with "-more".
RICH_ANSWERS, RICH_WORDS = 24, 900  # (its figures stand in exhibits, so a page of text says more in less room: D91)
SPLITS = {'Business Overview': ('Business Model', 'how the business makes money and runs day to day'),
          'Products & Services': ('Why Customers Choose {company}', 'what sets the products and services apart'),
          'Customers & Market': ('Market Position', "the market and the company's position in it"),
          'Operations & Team': ('Team & Ownership', "the team, its roles and the owner's involvement"),
          'Marketing & Traffic': ('Marketing Performance', 'what each marketing channel costs and returns, and what drives it'),
          'Suppliers & Inventory': ('Supply Chain & Inventory', 'warehousing, inventory, lead times, contracts and input costs')}
METRICS = 'key-metrics'
METRICS_TITLE = 'Key Operating Metrics'
MIN_METRICS, MAX_METRICS = 4, 14
# The questions whose answers are the business's operating figures, for the metrics page (a bank's "performance dashboard").
METRIC_WORDS = ('average order value', 'repeat', 'churn', 'lifetime value', 'acquisition cost', 'conversion', 'roas', 'ad spend',
                'traffic', 'visitor', 'follower', 'star rating', 'review', 'recurring revenue', 'inventory turn', 'shipments',
                'capacity', 'utiliz', 'retention', 'contract value', 'concentration', 'how many', 'top selling', 'number of',
                'gross margins', 'subscri', 'square footage', 'patients', 'referral')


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
    words = sum(len(a['answer'].split()) for a in page['answers'])
    if page['kind'] == 'required':  # the Business Overview always opens the section
        return page['title'] != COMPANY_TOPICS[0][0] and words < THIN_REQUIRED_WORDS
    return words < THIN_WORDS


# Topics a buyer reads as one: the second and later ones join the first the deck has, with the title of both (D91).
TOGETHER = ((('Technology & Platforms', 'Intellectual Property', 'Legal & Compliance'), 'Technology & Intellectual Property'),
            (('Suppliers & Inventory', 'Sales Channels & Fulfillment'), 'Supply Chain & Fulfillment'))


def _together(pages):
    """The topic pages with those that belong together on one page, where the first of them was."""
    for titles, name in TOGETHER:
        mine = [p for p in pages if p['title'] in titles]
        if len(mine) < 2:
            continue
        host = min(mine, key=lambda p: titles.index(p['title']))
        answers = [a for p in sorted(mine, key=lambda p: titles.index(p['title'])) for a in p['answers']]
        joined = {**host, 'title': name, 'answers': answers, 'sources': len(answers), 'body': '\n'.join(p['body'] for p in mine),
                  'reason': f"{host['reason']} {', '.join(p['title'] for p in mine if p is not host)} is on the same page."}
        first = pages.index(mine[0])
        kept = [p for p in pages if p not in mine]
        pages = kept[:first] + [joined] + kept[first:]
    return pages


def _merge_thin(pages):
    """The Company Overview's topic pages with two or more thin optional/industry topics merged into one "Further
    Business Details" page, where the first of them was."""
    thin = [page for page in pages if _thin(page)]
    if len(thin) == 1:
        return _fold_in(pages, thin[0])
    if not thin:
        return pages
    answers = [a for page in thin for a in page['answers']]
    titles = ', '.join(page['title'] for page in thin)
    merged = {'key': page_key(MERGED), 'title': merged_title([page['title'] for page in thin]), 'section': COMPANY,
              'layout': 'text',
              'body': _bullets([{'prompt': a['question'], 'answer': a['answer']} for a in answers]), 'kind': 'optional',
              'sources': len(answers), 'answers': answers,
              'reason': f'Optional page: {titles} each had little to say, so they '
                        f'share one page, drafted from {_plural(len(answers), "confirmed interview answer")}.'}
    first = pages.index(thin[0])
    kept = [page for page in pages if page not in thin]
    return kept[:first] + [merged] + kept[first:]


def _fold_in(pages, page):
    """One thin topic on its own joins the page before it (never a nearly empty slide): its answers and its name. A thin
    first page stays."""
    index = pages.index(page)
    if index == 0:
        return pages
    host = pages[index - 1]
    title = f"{host['title'].split(' & ')[0]}, {merged_title([host['title'].split(' & ')[-1], page['title']])}" \
        if ' & ' in host['title'] else merged_title([host['title'], page['title']])
    answers = host['answers'] + page['answers']
    joined = {**host, 'title': title if len(title) <= 60 else host['title'], 'answers': answers, 'sources': len(answers),
              'body': host['body'] + '\n' + page['body'],
              'reason': f"{host['reason']} {page['title']} had little to say on its own, so it shares this page."}
    return pages[:index - 1] + [joined] + pages[index + 1:]


def _best_facts(found, limit=10):
    """The strongest facts of the other topics for the Investment Highlights: one answer with a figure from each topic in
    turn, then the first answers without one."""
    groups = [sorted(rows, key=lambda r: not any(c.isdigit() for c in r['answer'])) for title, rows in found.items()
              if title != HIGHLIGHTS[0] and rows]
    chosen, depth = [], 0
    while groups and len(chosen) < limit and depth < 4:
        chosen += [rows[depth] for rows in groups if len(rows) > depth]
        depth += 1
    return chosen[:limit]


def merged_title(titles):
    """The title of a page that merges thin topics, from the topics themselves ("Marketing, Suppliers & Technology"),
    each by its first name; "Further Business Details" when that is too long for a title."""
    names = list(dict.fromkeys(t.split(' & ')[0].strip() for t in titles if t.strip()))
    if not names:
        return MERGED
    title = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} & {names[-1]}"
    return title if len(title) <= 60 else MERGED


def _words(page):
    return sum(len(a['answer'].split()) for a in page['answers'])


def _split_rich(pages, company):
    """A required topic page with more answers than one composed page holds becomes two pages, each with half the
    answers and its own focus (SPLITS)."""
    out = []
    for page in pages:
        split = SPLITS.get(page['title'])
        answers = page['answers']
        if not split or (len(answers) < RICH_ANSWERS and _words(page) < RICH_WORDS) or len(answers) < 4:
            out.append(page)
            continue
        half = (len(answers) + 1) // 2
        first, second = answers[:half], answers[half:]
        title = split[0].format(company=company)[:200]
        out.append({**page, 'answers': first, 'sources': len(first),
                    'body': _bullets([{'answer': a['answer']} for a in first])})
        out.append({**page, 'key': f"{page['key']}-more", 'title': title, 'focus': split[1], 'answers': second,
                    'sources': len(second), 'body': _bullets([{'answer': a['answer']} for a in second]),
                    'reason': f"{LABELS[page['kind']]}: the second page of {page['title']} (the seller's answers fill "
                              f'more than one page), drafted from {_plural(len(second), "confirmed interview answer")}.'})
    return out


def _metrics(rows):
    """Key Operating Metrics: the seller's operating figures (order value, retention, acquisition cost, capacity, ...) for
    the writer to set as figure tiles with what they mean. None when the seller gave fewer than MIN_METRICS of them. The
    financial figures are not repeated here: the Financial Summary has them."""
    found, seen = [], set()
    for row in rows:
        prompt = row['prompt'].lower()
        word = next((w for w in METRIC_WORDS if w in prompt), None)
        clean = facts_of([{'question': row['prompt'], 'answer': row['answer']}])
        if not word or not clean or not any(c.isdigit() for c in clean[0]['answer']):
            continue
        figures = frozenset(f.rstrip('.,') for f in re.findall(r'\d[\d,.]*', clean[0]['answer'])[:2])
        if (word, figures) in seen:  # the same figure asked for twice
            continue
        seen.add((word, figures))
        found.append(row)
    found = found[:MAX_METRICS]
    if len(found) < MIN_METRICS:
        return None
    return {'key': METRICS, 'title': METRICS_TITLE, 'section': EXECUTIVE, 'layout': 'text', 'body': _bullets(found),
            'kind': 'optional', 'sources': len(found),
            'answers': [{'question': r['prompt'], 'answer': r['answer']} for r in found],
            'reason': f"Included: {_plural(len(found), 'operating figure')} in the seller's answers."}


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
               TRENDS: 'Included because the approved financial review has more than one period to compare.',
               PROFIT_LOSS: 'Required: every period of the approved financial review, with growth and margins.',
               BRIDGE: 'Included because the latest period has add-backs or SDE components to bridge.',
               WORKSHEET: 'Included because the approved financial review has add-backs or SDE components to show.',
               WORKING: 'Included because the approved financial review has receivables, inventory and payables.',
               CLOSING: 'Required: the closing summary, with the code name and the key figures of the approved review.'}
    for key, page in built.items():
        page.update(kind='optional' if key in (WORKSHEET, TRENDS, BRIDGE, WORKING) else 'required', sources=periods, reason=reasons[key])
    bridge = next((b for b in built.get(BRIDGE, {}).get('blocks', []) if b['type'] == 'table'), None)
    if WORKSHEET in built and bridge and bridge['columns'] == built[WORKSHEET]['blocks'][0]['columns']:
        del built[WORKSHEET]
        built[BRIDGE].update(title='EBITDA & SDE Reconciliation', reason='Included because the approved financial review has add-backs or SDE components: the bridge of the latest '
                                                                         'period beside the reconciliation of every period.')
        excluded.append({'title': TITLES[WORKSHEET], 'kind': 'optional', 'reason': 'Not a page of its own: every period of it is in the table of the EBITDA & SDE Reconciliation page.'})
    elif WORKSHEET not in built:
        excluded.append({'title': TITLES[WORKSHEET], 'kind': 'optional',
                         'reason': 'Optional page: left out because the approved financial review has no add-backs or SDE '
                                   'components.'})
    return built, excluded


FOUNDED = re.compile(r'\b(?:founded|established|started|launched|opened)\s+(?:\w+\s+){0,4}?in\s+((?:19|20)\d\d)\b', re.I)
STAFF = re.compile(r'\b(\d[\d,]*\+?)\s+(?:full-time\s+)?(?:people|employees|staff|team members)\b', re.I)


def company_facts(answers):
    """[label, value] rows a buyer looks for first, when an answer states them: the founding year, where the company works, its team."""
    from .datasets import sites

    facts = facts_of([{'question': q.prompt, 'answer': q.answer} for q in answers if q.answer])
    texts, rows = [f['answer'] for f in facts], []
    founded = next((m.group(1) for m in map(FOUNDED.search, texts) if m), None)
    if founded:
        rows.append(['Founded', founded])
    places = [i['place'] for i in (sites(facts) or {'data': {'items': []}})['data']['items']]
    if places:
        rows.append(['Sites', ' and '.join(places[:2]) if len(places) < 3 else f'{len(places)} sites'])
    staff = next((m.group(1) for m in map(STAFF.search, texts) if m), None)
    if staff:
        rows.append(['Team', f'{staff} people'])
    return rows


def snapshot_rows(deal):
    """The Executive Summary's company snapshot rows the code knows ([label, value]): the business type, the website,
    the approved review's key figures and the price, after what the interview says of the company itself."""
    rows = company_facts(_buyer_answers(deal.interviews.order_by('-created_at').first()))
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
MARKET_CONTEXT = ('customers', 'growth')  # what buyers want and where demand goes: they complete the page


def _market_page(deal):
    """Industry & Market, from the broker's verified research on the industry and the market, with its sources
    footnoted. None without such research."""
    from .composition import sources_note

    from .market import parse

    items = list(deal.research_items.filter(verified_at__isnull=False, topic__in=MARKET_TOPICS).order_by('created_at'))
    published = [i for i in deal.research_items.filter(verified_at__isnull=False, topic__in=MARKET_CONTEXT) if parse(i.statement)]
    if not items and not published:  # a published survey of the buyers stands on this page too
        return None
    items += list(deal.research_items.filter(verified_at__isnull=False, topic__in=MARKET_CONTEXT).order_by('created_at'))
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


def _section_blocks(questions, synthetic=False):
    """The section's answers in interview order: prose answers grouped into question/answer blocks, each table or
    chart answer a table where it falls. A deal marked as a demonstration says so on every page, so its answers lose the
    importer's label; on any other deal the label stays."""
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
        pairs.append({'question': ' '.join(q.prompt.split())[:500], 'answer': (without_label(q.answer) if synthetic else q.answer.strip())[:5000]})
        if len(pairs) == MAX_QA:
            flush()
    flush()
    return blocks


def demo_answers(deal):
    """How many of the interview's buyer-ready answers are labelled as demonstration data."""
    return demo_labelled(q.answer for q in _buyer_answers(deal.interviews.order_by('-created_at').first()))


def _appendix(questions, synthetic=False):
    sections = {}
    for q in questions:
        sections.setdefault(' '.join((q.section_title or '').split()) or 'Interview', []).append(q)
    pages, keys = [], set()
    for section, found in sections.items():
        blocks = _section_blocks(found, synthetic)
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
    own = found[HIGHLIGHTS[0]]
    supporting = [r for r in _best_facts(found, 10 - len(own)) if r not in own] if len(own) < 8 else []
    enough = own or sum(len(r['answer'].split()) for r in supporting) >= MIN_HIGHLIGHT_WORDS
    page, left_out = _topic_page(HIGHLIGHTS[0], 'optional', own + supporting if enough else [], EXECUTIVE)
    if page:
        page['reason'] = (f"Included: every CIM shows why the business is worth owning, from {_plural(len(own), 'answer')} on "
                          f"its strengths and {_plural(len(supporting), 'supporting fact')} from the other topics.")
    add(page, left_out)
    metrics = _metrics(rows)
    if metrics:
        pages.append(metrics)
    pages.append({**financial[SUMMARY], 'section': EXECUTIVE})
    company = []
    for title, kind in COMPANY_TOPICS:
        add(*_topic_page(title, kind, found[title], COMPANY), into=company)
    for title, _ in industry:
        add(*_topic_page(title, 'industry', found[title], COMPANY, deal.industry), into=company)
    pages += _split_rich(_merge_thin(_together(company)), deal.company_name)
    market = _market_page(deal)
    if market:
        pages.append(market)
    for key in (TRENDS, PROFIT_LOSS, BRIDGE, WORKSHEET, WORKING):
        if key in financial:
            pages.append({**financial[key], 'section': FINANCIAL})
    closing = []
    for title, kind in GROWTH_TOPICS:
        add(*_topic_page(title, kind, found[title], GROWTH), into=closing)
    if len(closing) == 2 and _words(closing[1]) < THIN_CLOSING_WORDS:  # a line on the sale shares the growth page
        growth, sale = closing
        closing = [{**growth, 'title': 'Growth & Transition', 'answers': growth['answers'] + sale['answers'],
                    'sources': growth['sources'] + sale['sources'], 'body': growth['body'] + '\n' + sale['body'], 'families': ['grid'],
                    'focus': 'the opportunities a new owner can pursue, then (one card each) why the owner is selling and how the '
                             'owner supports the transition',
                    'reason': f"{growth['reason']} {sale['title']} had little to say on its own, so it shares this page."}]
    pages += closing
    pages += _appendix(answers, deal.is_synthetic)
    return {'pages': pages, 'excluded': excluded}
