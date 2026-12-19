"""The CIM's AI writer (Track B4): a background job that turns the outline's narrative pages into buyer-facing text.

The job plans the pages (collateral.outline), then writes each narrative page with one AI call: the company overview
and growth topics first, the Executive Summary last (it summarises the pages written before it). A page gets a takeaway
`headline` and new `body` text, written only from:

* the seller's buyer-ready answers the outline assigned to that page (never an unconfirmed suggestion);
* verified research findings on the page's topics (cited in the page's `research_item_ids`);
* the deal's facts from the broker intake;
* key figures the code computed from the approved financial review (on the pages where a buyer expects figures), so
  the AI never does arithmetic.

Code checks every reply before it is used: every dollar amount, percentage and other number must appear in the page's
inputs (written the same or another usual way: $1.2M, $1.2 million, $1,200,000); no internal wording (the interview,
the financial review, the broker, placeholders); a headline of one short line; text that fits the page at 13 pt or
larger. A reply that fails is asked for again (operations.ai escalates); a page with no usable reply keeps its
rule-based draft, and the version gets one Major finding naming the pages and why. When the AI cannot run at all
(rate limit, budget, no model) the remaining pages keep their drafts the same way: the CIM is still produced on time,
and nothing reaches a buyer unreviewed. Financial pages, the closing summary and the appendix are never written by the
AI. Progress (step, page k of n, the 15-minute target) is kept in the job's checkpoint for the CIM page.
"""
import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from dealhack.services.jobs import create_job
from dealhack.tasks import JobFailed, enqueue, handler
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json
from operations.models import Job

from .composition import _money
from .financial_pages import KEYS as FINANCIAL_KEYS
from .listing_rules import FIGURE_RE, _money_forms, figure_tokens
from .pptx_builder import MAX_POINTS, body_room, fits, points_room

KIND = 'cim_write'
KINDS = (KIND, 'cim_autodraft')  # the automatic first draft runs the same writer
TARGET_MINUTES = 15  # the client's target: the CIM ready within 15 minutes of the last input
ALIVE_FOR = timedelta(minutes=4)  # a run records a sign of life at least every ~2 minutes (operations.ai._alive)
EXECUTIVE = 'executive-summary'
APPENDIX = 'Appendix'
MIN_SIZE = 13  # the page text must fit its box at this size or larger
MAX_HEADLINE = 100
HEADLINE_WORDS = 12  # the limit as models can count it (they miss character counts by 10% or more)
WORDS = {False: 220, True: 140}  # the words asked for: full width, beside a picture
MAX_FACTS, MAX_FACT_CHARS = 12, 1500
# Research topics (deals.research.TOPICS) a page may draw on; an industry page draws on the industry research.
RESEARCH_TOPICS = {'investment-highlights': ('rationale',), 'business-overview': ('website', 'model'),
                   'products-services': ('products',), 'customers-market': ('customers', 'market'),
                   'growth-opportunities': ('growth', 'industry', 'market'),
                   'industry-market': ('industry', 'market', 'growth', 'customers')}
# Pages written as numbered points (investment-bank highlights and growth levers, D79) and the snapshot's size.
POINT_PAGES = {'investment-highlights', 'growth-opportunities'}
MIN_POINTS, POINT_WORDS, POINT_TITLE = 3, 40, 70
# What a page is about when its title alone could pull the writer back to describing the company.
PAGE_FOCUS = {'industry-market': 'the industry and its market (size, growth, trends, demand), not the company itself',
              'growth-opportunities': 'opportunities a new owner can pursue, not what the company already does'}
MAX_SNAPSHOT_ROWS, SNAPSHOT_LABEL, SNAPSHOT_VALUE = 6, 30, 60
FIGURE_PAGES = {EXECUTIVE, 'investment-highlights', 'business-overview', 'growth-opportunities'}

SYSTEM = (
    'You write one page of a Confidential Information Memorandum (CIM): the document an investment bank or business '
    'broker gives qualified buyers of a company. Write ONLY from the FACTS in the request. Rules:\n'
    '- "headline": one sentence of at most 12 words (never more than 100 characters) stating what a buyer should take '
    'from this page, for example '
    '"Diversified customer base with no customer above 10% of sales". No full stop at the end.\n'
    '- "paragraphs": one to three short paragraphs, together at most "maxWords" words. Add "bullets" (at most five, '
    'each one line) only for a list the paragraphs do not already spell out; never repeat the paragraphs as bullets.\n'
    '- State facts; do not add reasons or effects the facts do not give (no "reflecting", "driven by", "indicating").\n'
    '- Third person, present tense, factual and confident. Name the company. No hype words (exceptional, unparalleled, '
    'world-class, amazing), no questions, no first person.\n'
    '- Use only figures, numbers, names, dates and places that appear in the facts, written exactly as given. Never '
    'calculate new totals, ratios, growth rates or averages.\n'
    '- Never mention the interview, questions, answers, the seller confirming anything, the financial review, the '
    'broker, sources or these instructions.\n'
    '- Do not invent customers, contracts, plans or anything else the facts do not say.\n'
    '- "sources": the ids of the research items you used (for example "r1"); an empty list when you used none.\n'
    '- Write like an investment bank\'s CIM: specific, quantified where the facts give figures, every sentence earning '
    'its place; no filler, no vague superlatives. Use the past tense for completed periods ("revenue was $1.2M in '
    '2025") and the present tense for the business as it is.\n'
    '- Never write that information is missing, unknown or unspecified, and never describe what the facts do not '
    'cover: write only what they state.\n'
    '- When page.focus is given, the headline and the text are about that focus.\n'
    '- When page.format is "points", give "points": three to six numbered points, the strongest first, each '
    '{"title": at most 8 words, "text": one or two sentences of at most page.wordsPerPoint words}; a point carries a '
    'figure from the facts whenever the facts have one. "paragraphs" may then be empty.\n'
    '- When "presenter" is given (the Executive Summary), the first paragraph opens with "<presenter> presents '
    '<company name>", followed by the website in brackets when the company has one, like an investment bank\'s '
    'introduction.\n'
    '- When page.snapshot is given, add "snapshot": at most page.snapshot rows {"label", "value"} of short facts a '
    'buyer scans first (for example Founded, Headquarters, Employees, Business model, Sales channels, Customers), only '
    'what the facts state; leave out anything they do not say. Never repeat financial figures there.\n'
    'Return ONLY JSON: {"headline": "...", "paragraphs": ["..."], "bullets": [], "points": [], "snapshot": [], '
    '"sources": []}.'
)


# ---- checks on a reply ---------------------------------------------------------------------------

MONEY_WORDS = re.compile(r'(\$\s?\d[\d,]*(?:\.\d+)?)\s?(million|mm|m|thousand|k|billion|bn|b)\b', re.I)
UNITS = {'million': 'M', 'mm': 'M', 'm': 'M', 'thousand': 'K', 'k': 'K', 'billion': 'B', 'bn': 'B', 'b': 'B'}
MONEY_TOKEN = re.compile(r'^\$(\d[\d,]*(?:\.\d+)?)([MKB]?)$')
NUMBER_RE = re.compile(r'\d[\d,]*(?:\.\d+)?')
BULLET_MARK = re.compile(r'^\s*(?:[-*•▪●–]|\d+[.)])\s+')
INTERNAL_RE = re.compile(
    r'seller interview|interview answers?|questionnaire|financial review|answered questions?|seller confirmed'
    r'|(?:confirmed|written|provided|stated) by the (?:seller|owner|broker)|\bthe broker\b'
    r'|according to the (?:seller|owner|material|facts|notes|interview|answers?)'
    r'|\b(?:the|this|these) answers?\b|(?:the )?(?:facts|materials?) (?:given|provided|supplied)'
    r'|\bas an ai\b|language model|placeholder|lorem ipsum|\btbd\b|\btbc\b|\[[^\]]*\]|\{[^}]*\}', re.I)


def _normalize(text):
    """$1.2 million -> $1.2M, so an amount written in words is checked like the same amount in figures."""
    return MONEY_WORDS.sub(lambda m: m.group(1).replace(' ', '') + UNITS[m.group(2).lower()], str(text or ''))


def _numbers(text):
    return {n.replace(',', '') for n in NUMBER_RE.findall(text)}


UNIT_WORDS = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen '
              'seventeen eighteen nineteen').split()
TEN_WORDS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
WORD_NUMBER = re.compile(r'\b(?:(%s)(?:[\s-](%s))?|(%s))\b' % ('|'.join(TEN_WORDS), '|'.join(UNIT_WORDS[1:10]),
                                                              '|'.join(UNIT_WORDS)), re.IGNORECASE)


def _word_numbers(text):
    """Numbers up to 99 written in words ("Ninety days", "twenty-five partners"), as digits."""
    found = set()
    for tens, unit, small in WORD_NUMBER.findall(text):
        if tens:
            found.add(str(20 + 10 * TEN_WORDS.index(tens.lower()) + (UNIT_WORDS.index(unit.lower()) if unit else 0)))
        else:
            found.add(str(UNIT_WORDS.index(small.lower())))
    return found


def allowed(material):
    """(figures, numbers) the writer may use: each dollar amount and percentage of the material in the ways copy writes
    it ($1,200,000 = $1.2M = $1200K; 58.3% = 58%), and every other number in it, in figures or in words."""
    text = _normalize(material)
    figures = set()
    for token in figure_tokens(text):
        figures.add(token)
        try:
            if token.endswith('%'):
                value = Decimal(token[:-1])
                figures |= {f'{value:.0f}%', f'{value:.1f}%'}
                continue
            match = MONEY_TOKEN.match(token)
            if match:
                scale = {'': 1, 'K': 1000, 'M': 1_000_000, 'B': 1_000_000_000}[match.group(2)]
                figures |= _money_forms(Decimal(match.group(1).replace(',', '')) * scale)
        except InvalidOperation:
            continue
    return figures, _numbers(text) | _word_numbers(text)


def unsupported(text, material):
    """The figures and numbers in `text` that are not in `material`, in the order written."""
    figures, numbers = allowed(material)
    text = _normalize(text)
    found = [token for token in figure_tokens(text) if token not in figures]
    found += sorted(_numbers(FIGURE_RE.sub(' ', text)) - numbers, key=text.find)
    return list(dict.fromkeys(found))


PLAIN_HYPHENS = {0x2010: '-', 0x2011: '-'}  # models write (non-breaking) hyphens; fonts and checks want "-"


def _tidy(value):
    """Markdown marks dropped, hyphens made plain; split() also turns non-breaking and narrow spaces into plain ones."""
    text = str(value).translate(PLAIN_HYPHENS).replace('**', '').replace('__', '').replace('`', '')
    return ' '.join(text.lstrip('#').split())


def parse_reply(text, points=False):
    """{'headline', 'body', 'sources', 'points', 'snapshot'} from the writer's JSON. The body is the paragraphs, a blank
    line apart, then the bullets as "• " lines; on a points page (points=True) it is the numbered points as text, and
    paragraphs may be empty. Raises ValueError when the reply is not the expected JSON."""
    data = extract_json(text)
    shape = 'expected {"headline": "...", "paragraphs": ["..."], "bullets": [], "sources": []}'
    if not isinstance(data, dict):
        raise ValueError(shape)
    headline, paragraphs = data.get('headline'), data.get('paragraphs')
    bullets, sources = data.get('bullets') or [], data.get('sources') or []
    if not isinstance(headline, str) or not isinstance(paragraphs, list) or not isinstance(bullets, list) \
            or not isinstance(sources, list):
        raise ValueError(shape)
    paragraphs = [p for p in (_tidy(p) for p in paragraphs if isinstance(p, str)) if p]
    bullets = [b for b in (_tidy(BULLET_MARK.sub('', b)) for b in bullets if isinstance(b, str)) if b]
    found = []
    for item in data.get('points') or [] if isinstance(data.get('points'), list) else []:
        if isinstance(item, dict) and _tidy(item.get('title') or ''):
            found.append({'title': _tidy(item['title']).rstrip('.:'), 'text': _tidy(item.get('text') or '')})
    rows = []
    for row in data.get('snapshot') or [] if isinstance(data.get('snapshot'), list) else []:
        if isinstance(row, dict) and _tidy(row.get('label') or '') and _tidy(row.get('value') or ''):
            rows.append([_tidy(row['label']).rstrip(':'), _tidy(row['value'])])
    if points:
        # The slide numbers the points; as text they are bullets, so the numbering is never taken for a figure.
        body = '\n'.join(f"• {p['title']}: {p['text']}".rstrip(': ') for p in found)
    else:
        if not paragraphs:
            raise ValueError('the reply has no paragraphs')
        body = '\n\n'.join(paragraphs) + ('\n\n' + '\n'.join(f'• {b}' for b in bullets) if bullets else '')
    return {'headline': _tidy(headline).rstrip('.,;:—–- ').strip(), 'body': body, 'points': found, 'snapshot': rows,
            'sources': [str(s).strip() for s in sources if isinstance(s, (str, int)) and not isinstance(s, bool)]}


def points_from_body(body):
    """Numbered points from their text form ("• Title: text" lines), after an edit of the page text."""
    points = []
    for line in str(body or '').split('\n'):
        line = BULLET_MARK.sub('', line).strip()
        if not line:
            continue
        title, _, text = line.partition(': ')
        points.append({'title': title.strip(), 'text': text.strip()})
    return points[:MAX_POINTS]


def reply_problem(text, material, pictured=False, points=False, snapshot=False):
    """Why a reply cannot be used on the page, or None. `points`: a numbered points page; `snapshot`: the Executive
    Summary, whose text sits beside the company snapshot."""
    try:
        parsed = parse_reply(text, points)
    except ValueError as exc:
        return str(exc) or 'not valid JSON'
    headline, body = parsed['headline'], parsed['body']
    if points and not MIN_POINTS <= len(parsed['points']) <= MAX_POINTS:
        return f'give three to six points (the reply has {len(parsed["points"])})'
    for row in parsed['snapshot'][:MAX_SNAPSHOT_ROWS]:
        if len(row[0]) > SNAPSHOT_LABEL or len(row[1]) > SNAPSHOT_VALUE:
            return f'snapshot row "{row[0]}" is too long: a label of at most {SNAPSHOT_LABEL} characters, a value of at most {SNAPSHOT_VALUE}'
    if not headline:
        return 'the headline is empty'
    if len(headline) > MAX_HEADLINE or '\n' in headline:
        return (f'the headline is {len(headline)} characters; it must be one line of at most {MAX_HEADLINE} '
                f'characters, about {HEADLINE_WORDS} words: shorten it')
    # The numbers of numbered points are layout, not figures: points are checked as "title: text".
    text_part = '\n'.join(f"{p['title']}: {p['text']}" for p in parsed['points']) if points else body
    whole = '\n'.join([headline, text_part, *(f'{a}: {b}' for a, b in parsed['snapshot'])])
    internal = INTERNAL_RE.search(whole)
    if internal:
        return f'internal wording that buyers must not see: "{internal.group(0)}"'
    extra = unsupported(whole, material)
    if extra:
        return 'figures or numbers that are not in the facts: ' + ', '.join(extra)
    if points:
        width, height = points_room(headline, len(parsed['points']))
        for number, point in enumerate(parsed['points'], start=1):
            if len(point['title']) > POINT_TITLE:
                return f'point {number}\'s title is too long: at most 8 words'
            if not fits(point['text'], width, height, 11):
                return f'point {number} is too long for its card: at most {POINT_WORDS} words'
        return None
    width, height = body_room(headline, pictured and not snapshot, snapshot)
    if not fits(body, width, height, MIN_SIZE):
        return (f'the text is too long for the page ({len(body.split())} words); write at most '
                f'{WORDS[bool(pictured)]} words')
    return None


# ---- the inputs of a page --------------------------------------------------------------------------

def narrative(page):
    """A page the writer writes: a text page of the outline outside the appendix, not a financial page."""
    return (bool(page.get('key')) and page.get('layout') == 'text' and page.get('section') != APPENDIX
            and page['key'] not in FINANCIAL_KEYS)


def key_figures(deal):
    """The key figures of the approved financial review, as on the Financial Summary's tiles ("Revenue (2025): $1.2M")."""
    from .financial_pages import _periods, _tiles, approved_review

    review = approved_review(deal)
    if review is None:
        return []
    periods, addbacks = _periods(review)
    if not periods:
        return []
    return [f"{tile['label']} ({tile['note']}): {tile['value']}" for tile in _tiles(review, periods, addbacks)]


def _company(deal):
    company = {'name': deal.company_name, 'industry': deal.industry, 'description': ' '.join((deal.description or '').split())}
    if deal.website:
        company['website'] = deal.website
    if deal.price_type == 'open':
        company['price'] = 'Open to offers'
    elif deal.asking_price:
        company['price'] = f'Asking price: {_money(deal.asking_price)}'
    return company


def _research(deal):
    """{topic: [statement]} of the deal's verified research findings."""
    found = {}
    for item in deal.research_items.filter(verified_at__isnull=False).order_by('created_at'):
        found.setdefault(item.topic, []).append(item)
    return found


def page_request(page, answers, company, figures, research, written, pictured, presenter=''):
    """(prompt, material, refs) for one page: refs maps r1.. to research finding ids."""
    key = page['key']
    payload = {'page': {'title': page['title'], 'section': page.get('section', ''), 'maxWords': WORDS[bool(pictured)]},
               'company': company}
    if key in POINT_PAGES:
        payload['page'].update(format='points', wordsPerPoint=POINT_WORDS)
    if key in PAGE_FOCUS:
        payload['page']['focus'] = PAGE_FOCUS[key]
    if key == EXECUTIVE:
        payload['page']['maxWords'] = WORDS[True]  # the text shares the slide with the snapshot
        payload['page']['snapshot'] = MAX_SNAPSHOT_ROWS
        if presenter:
            payload['presenter'] = presenter
    facts = [{'question': ' '.join(a['question'].split()), 'answer': ' '.join(a['answer'].split())[:MAX_FACT_CHARS]}
             for a in answers[:MAX_FACTS]]
    if facts:
        payload['facts'] = facts
    if key in FIGURE_PAGES and figures:
        payload['figures'] = figures
    topics = RESEARCH_TOPICS.get(key, ('industry',) if page.get('kind') == 'industry' else ())
    items = list(dict.fromkeys(item for topic in topics for item in research.get(topic, [])))
    refs = {f'r{n}': str(item.id) for n, item in enumerate(items, start=1)}
    if items:
        payload['research'] = [{'id': ref, 'text': ' '.join(item.statement.split())} for ref, item in zip(refs, items)]
    if key == EXECUTIVE and written:
        payload['pages'] = written
    material = '\n'.join([*company.values(), *(f"{f['question']} {f['answer']}" for f in facts),
                          *payload.get('figures', []), *(r['text'] for r in payload.get('research', [])),
                          *(f"{p['title']}: {p['headline']}. {p['text']}" for p in payload.get('pages', []))])
    prompt = 'Write this CIM page from its facts.\n' + json.dumps(payload, ensure_ascii=False)
    return prompt, material, refs


def write_page(deal, job, page, answers, company, figures, research, written, pictured):
    """The page with the writer's headline, text (or numbered points), snapshot rows and citations. Raises
    AiRejected / AiBlocked when it could not."""
    from .composition import sources_note
    from deals.models import ResearchItem

    points, snapshot = page['key'] in POINT_PAGES, page['key'] == EXECUTIVE
    presenter = deal.organization.name if snapshot else ''
    prompt, material, refs = page_request(page, answers, company, figures, research, written, pictured, presenter)
    if presenter:
        material = f'{presenter}\n{material}'
    text = ai_complete(KIND, prompt, system=SYSTEM, deal=deal, job=job, agent='writer', confidential=True,
                       validate=lambda reply: reply_problem(reply, material, pictured, points, snapshot))
    parsed = parse_reply(text, points)
    page = {**page, 'headline': parsed['headline'], 'body': parsed['body']}
    page.pop('points', None)
    if points:
        page['points'] = parsed['points']
    if snapshot:
        known = {label.lower() for label, _ in page.get('snapshot') or []}
        seen = {value.lower() for _, value in page.get('snapshot') or []}
        rows = []
        for label, value in parsed['snapshot'][:MAX_SNAPSHOT_ROWS]:
            if label.lower() not in known and value.lower() not in seen:  # no fact twice under two labels
                rows.append([label, value])
                seen.add(value.lower())
        if rows or page.get('snapshot'):
            page['snapshot'] = (rows + list(page.get('snapshot') or []))[:9]
    cited = list(dict.fromkeys(refs[s] for s in parsed['sources'] if s in refs))
    page.pop('research_item_ids', None)
    if cited:
        page['research_item_ids'] = cited
        note = sources_note(ResearchItem.objects.filter(id__in=cited).order_by('created_at'))
        if note:
            page['sources_note'] = note
    return page


# ---- the job -------------------------------------------------------------------------------------

def _progress(job, **changes):
    job.checkpoint = {**job.checkpoint, **changes}
    Job.objects.filter(id=job.id).update(checkpoint=job.checkpoint, updated_at=timezone.now())


def _reason(exc):
    """The last problem of an AI step, in words for the broker (without the task's internal name)."""
    text = str(exc)
    return text.rsplit('attempt(s): ', 1)[-1] if isinstance(exc, AiRejected) else text.rstrip('.')


def _report(cim, pages, kept):
    """One Major finding for the pages the writer could not write ({page index: reason})."""
    from .models import ReviewItem

    if not kept:
        return
    names = ', '.join(f'page {i + 1} ({pages[i]["title"]})' for i in sorted(kept))
    reasons = list(dict.fromkeys(kept[i] for i in sorted(kept)))
    message = (f'The AI writer could not write {names}: {"; ".join(reasons)}. '
               f'{"This page shows" if len(kept) == 1 else "These pages show"} the seller\'s answers as drafted: edit '
               f'{"it" if len(kept) == 1 else "them"} or request a revision, or waive this finding with a reason.')[:4000]
    if cim.review_items.filter(kind=ReviewItem.Kind.FINDING, status=ReviewItem.Status.OPEN, message=message).exists():
        return  # the same pages were saved again (no new version)
    ReviewItem.objects.create(deal=cim.deal, cim=cim, kind=ReviewItem.Kind.FINDING,
                              check_type=ReviewItem.CheckType.EDITORIAL, severity=ReviewItem.Severity.MAJOR,
                              page_number=next(iter(kept)) + 1 if len(kept) == 1 else None, message=message)


def run(job, notes):
    """Plan, write and save the CIM. Returns the job's final checkpoint."""
    from . import images as cim_images
    from .cim import CimError, draft_pages, save_pages
    from .composition import compose

    deal = job.deal
    _progress(job, step='outline')
    plan = compose(deal)
    pages = draft_pages(plan)
    answers = {p['key']: p.get('answers') or [] for p in plan['pages'] if p.get('key')}
    order = [i for i, p in enumerate(pages) if narrative(p) and p['key'] != EXECUTIVE]
    order += [i for i, p in enumerate(pages) if narrative(p) and p['key'] == EXECUTIVE]
    try:  # the cover and a few text pages get pictures when the broker has placed none (D79)
        from .autopicture import choose_pictures

        choose_pictures(deal, pages, job)
    except Exception:  # noqa: BLE001 - pictures never stop the CIM
        import logging

        logging.getLogger(__name__).exception('CIM pictures for deal %s were not chosen', deal.id)
    pictured = set(cim_images.placed(deal, pages)['pages'])
    company, figures, research = _company(deal), key_figures(deal), _research(deal)
    written, summaries, kept, stopped = [], [], {}, None
    _progress(job, step='writing', done=0, total=len(order), page='')
    for done, index in enumerate(order):
        page = pages[index]
        if stopped:
            kept[index] = stopped
            continue
        _progress(job, done=done, page=page['title'])
        try:
            pages[index] = write_page(deal, job, page, answers.get(page['key'], []), company, figures, research,
                                      summaries, index + 1 in pictured)
        except AiRejected as exc:  # this page's replies could not be used: keep its draft, write the others
            kept[index] = f'its replies did not pass the checks ({_reason(exc)})'
            continue
        except AiBlocked as exc:  # the AI cannot run now (rate limit, budget, set-up): keep the remaining drafts
            stopped = f'the AI stopped ({_reason(exc)})'
            kept[index] = stopped
            continue
        written.append(page['key'])
        summaries.append({'title': page['title'], 'headline': pages[index]['headline'],
                          'text': pages[index]['body'].split('\n\n')[0]})
    _progress(job, step='saving', done=len(order), page='')
    try:
        cim = save_pages(deal, pages, None, notes)
    except CimError as exc:
        raise JobFailed(str(exc))
    _report(cim, pages, kept)
    message = (f'The AI writer wrote {len(written)} of {len(order)} pages.' if order else 'There were no pages to write.')
    return {**job.checkpoint, 'step': 'done', 'written': written, 'kept': [pages[i]['key'] for i in kept],
            'cim': str(cim.id), 'version': cim.number, 'message': message}


@handler(KIND)
def write(job):
    return run(job, job.checkpoint.get('notes') or 'Written by the AI writer')


def latest_job(deal):
    return Job.objects.filter(kind__in=KINDS, deal=deal).order_by('-created_at').first()


def is_active(job):
    """Queued or running with a recent sign of life (a run whose worker stopped no longer counts after ALIVE_FOR)."""
    if job is None or job.updated_at <= timezone.now() - ALIVE_FOR:
        return False
    return job.status == Job.Status.RUNNING or (job.status == Job.Status.QUEUED and not job.error)


def writing(deal):
    return is_active(latest_job(deal))


def start(deal, notes):
    """Queue a writer run for the deal (it runs at once in inline mode). Refused while one is running."""
    from .cim import CimError

    if writing(deal):
        raise CimError('The CIM is being written. Wait until it finishes (this page updates by itself).', status=409)
    count = Job.objects.filter(kind=KIND, deal=deal).count()
    job, created = create_job(kind=KIND, idempotency_key=f'cim-write:{deal.id}:{count + 1}', deal=deal)
    if created:
        job.checkpoint = {'step': 'queued', 'notes': notes[:200]}
        job.save(update_fields=['checkpoint', 'updated_at'])
        enqueue(job)
        job.refresh_from_db()
    return job


def writer_state(deal):
    """What the CIM page shows about the writer: {state, step, done, total, page, startedAt, finishedAt, message,
    version, targetMinutes}. state: off (never ran), queued, running, done, blocked or failed. The 15-minute clock
    starts when the run is queued (the inputs were complete)."""
    job = latest_job(deal)
    checkpoint = (job.checkpoint or {}) if job else {}
    if job is None:
        state, message = 'off', ''
    elif is_active(job):
        state, message = job.status, ''
    elif job.status == Job.Status.SUCCEEDED:
        state, message = 'done', checkpoint.get('message') or ''
    elif job.status == Job.Status.BLOCKED:
        state, message = 'blocked', job.error or 'The CIM could not be written.'
    else:
        state = 'failed'
        message = f'The CIM could not be written: {job.error[:300]}' if job.error else 'Writing stopped before it finished.'
    return {'state': state, 'step': checkpoint.get('step', ''), 'done': checkpoint.get('done', 0),
            'total': checkpoint.get('total', 0), 'page': checkpoint.get('page', ''),
            'startedAt': job.created_at.isoformat() if job else None,
            'finishedAt': job.finished_at.isoformat() if job and job.finished_at else None,
            'message': message, 'version': checkpoint.get('version'), 'targetMinutes': TARGET_MINUTES}
