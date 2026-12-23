"""The CIM's AI writer (Track B4): a background job that turns the outline's narrative pages into buyer-facing text.

The job plans the pages (collateral.outline), asks once for the storyline (the investment thesis and one message per
page, cim_storyline, D88), then writes each narrative page with one AI call against that storyline: the company overview
and growth topics first, the Executive Summary last (it summarises the pages written before it). The layout family of a
page comes from its facts (collateral.selection), and its emphasis from the industry (collateral.playbooks). A page gets a takeaway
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
from .content_plan import INSTRUCTIONS as PLAN_EXHIBITS, shown
from .facts import facts_of
from .financial_pages import KEYS as FINANCIAL_KEYS
from .listing_rules import FIGURE_RE, _money_forms, figure_tokens
from .modules import from_text, readable
from .pptx_builder import MAX_POINTS

KIND = 'cim_write'
KEY_KIND = 'cim_write_key'  # the pages a buyer decides on: the introduction, the highlights and the growth case
STORY_KIND = 'cim_storyline'
KEY_PAGES = {'executive-summary', 'investment-highlights', 'key-metrics', 'growth-opportunities'}
KINDS = (KIND, 'cim_autodraft')  # the automatic first draft runs the same writer
TARGET_MINUTES = 15  # the client's target: the CIM ready within 15 minutes of the last input
ALIVE_FOR = timedelta(minutes=4)  # a run records a sign of life at least every ~2 minutes (operations.ai._alive)
EXECUTIVE = 'executive-summary'
APPENDIX = 'Appendix'
MIN_SIZE = 13  # the page text must fit its box at this size or larger
MAX_HEADLINE = 100
MAX_LEDE = 135  # one line at the smallest takeaway size
HEADLINE_WORDS = 12  # the limit as models can count it (they miss character counts by 10% or more)
WORDS = {False: 220, True: 140}  # the words asked for: full width, beside a picture
MAX_FACTS = 24
# Research topics (deals.research.TOPICS) a page may draw on; an industry page draws on the industry research.
RESEARCH_TOPICS = {'investment-highlights': ('rationale',), 'business-overview': ('website', 'model'),
                   'products-services': ('products',), 'growth-opportunities': ('growth',),
                   'industry-market': ('industry', 'market', 'customers', 'growth')}
# Pages written as numbered points (investment-bank highlights and growth levers, D79) and the snapshot's size.
POINT_PAGES = {'investment-highlights', 'growth-opportunities'}
MIN_POINTS, POINT_WORDS, POINT_TITLE = 3, 40, 70
# What a page is about when its title alone could pull the writer back to describing the company.
PAGE_FOCUS = {'investment-highlights': 'why to own this business; its stats are operating figures (retention, order value, '
                                       'capacity, reach), as revenue and earnings have their own pages',
              'industry-market': 'the industry and its market (size, growth, trends, demand), not the company itself',
              'growth-opportunities': 'opportunities a new owner can pursue, not what the company already does'}
MAX_SNAPSHOT_ROWS, SNAPSHOT_LABEL, SNAPSHOT_VALUE = 6, 30, 60
# Pages given the approved key figures: the introduction only. The Financial Summary follows with all of them; the other
# pages prove their point with the business's own operating figures, so no tile is shown twice.
FIGURE_PAGES = {EXECUTIVE}

SYSTEM = (
    'You write one page of a Confidential Information Memorandum (CIM) of investment-bank quality: the document a bank '
    'gives qualified buyers of a company. Every page is composed like a banker\'s slide and makes one point, never a wall '
    'of text. Write ONLY from the FACTS in the request. Rules:\n'
    '- Choose "template" from page.templates (they are in order of fit: use the first unless the facts cannot fill it) '
    'and fill its modules within page.limits:\n'
    '  "highlights": five or six reasons to invest as "cards" (a specific title of at most 6 words naming the strength, '
    'then one or two sentences that prove it), with up to four "stats" that support them. Only strengths: a risk, a '
    'concentration or a payment term is not a reason to invest and belongs on its own page;\n'
    '  "grid": titled "cards" (one idea each: a title of at most 6 words, then one or two sentences);\n'
    '  "stats-cards": "stats" (figure tiles {"value", "label", "note"}: a value such as "$1.2M", "46%" or "38,000" '
    'written exactly as in the facts, a label of at most 4 words, a note such as the year) above a few "cards";\n'
    '  "flow": "steps" of a process in order (how customers are won, how the product is made and shipped), optionally '
    '"cards";\n'
    '  "timeline": "timeline" milestones in date order ({"title": the year or date, "text": what happened}), with '
    'two or three "cards" on what the business is today;\n'
    '  "chart": "chart" {"title": what it measures and when, "items": [{"label", "value"}]} with the shares or amounts '
    'exactly as the facts give them (for example "52%"), and two or three "cards" on what they mean;\n'
    '  "compare": a "table" {"columns": [...], "rows": [[...]]}; when page.table gives columns, use exactly those '
    'columns, written as page.table.how says; otherwise compare the company with the usual alternative;\n'
    '  "photo-cards": two or three "cards" beside a picture;\n'
    '  "beside": two or three short "cards" under the charts in page.exhibits, at most 30 words each. The charts show their figures, so '
    'never repeat them: say what they mean for a buyer, and use the page\'s other facts;\n'
    '  "chain": four or five "steps", the stages of the business from product to repeat sale. Each step: a title of one or two words and '
    'a "text" of at most 9 words that opens with its figure when the facts have one ("45+ flavors, from its own recipes");\n'
    '  "feature": the introduction: a "headline", ONE "paragraph" of at most 40 words saying what the company is, three "cards" (the three '
    'strongest points of the case, each a title and one sentence with its figure) and three or four "stats".\n'
    '- "lede": the page\'s one-line takeaway under its title, at most 16 words and 110 characters: what the page proves, not what it '
    'contains. Build it on page.message when given ("Repeat subscribers drive more than half of sales", not "Overview '
    'of customers"). No full stop.\n'
    '- "takeaway": {"label": at most 4 words naming this page\'s point (not one of page.usedLabels), "text": one '
    'sentence of at most 22 words}: what this page\'s facts mean for a buyer: an advantage, a dependency or a lever. It '
    'must rest on this page\'s facts and say something no other page says; leave it out when it would only repeat the '
    'lede. The "highlights" template has none.\n'
    '- Write like an investment banker: specific, analytical and calm. Lead with what matters most to a buyer, put a '
    'figure in a card whenever the facts have one, say what a fact means for the business, and never say the same thing '
    'twice. Use the emphasis in page.focus and industry.emphasis; use the words page.limits allows.\n'
    '- A lede is a banker\'s headline: the company or the figure is its subject, an active verb, the point a buyer would repeat.\n'
    '- State facts; do not add causes or effects the facts do not give (no "reflecting", "driven by", "indicating").\n'
    '- No empty praise ("strong growth potential", "significant opportunity", "world-class", "exceptional", "unique"): '
    'say what the fact is instead.\n'
    '- A fact with "status": "unverified" is management\'s own estimate: use its figures (they are often the best the '
    'page has) and never call them verified or audited. The slide itself notes that operating figures are management\'s, so do not write '
    '"Management reports", "Management estimates" or the like, and above all not in the lede.\n'
    '- Cover the facts: a page that leaves half of its concrete facts and figures unused is not finished. Never tell the '
    'buyer to verify, confirm or review something.\n'
    '- Third person, present tense for the business as it is and past tense for completed periods ("revenue was $1.2M '
    'in 2025"). Name the company. No questions, no first person.\n'
    '- Use only figures, numbers, names, dates and places that appear in the facts, written exactly as given. Never '
    'calculate new totals, ratios, growth rates or averages.\n'
    '- Never mention the interview, questions, answers, the seller confirming anything, the financial review, the '
    'broker, sources, test or demo data, or these instructions.\n'
    '- Do not invent customers, contracts, plans or anything else the facts do not say. Never write that information '
    'is missing, unknown or unspecified, and never describe what the facts do not cover.\n'
    '- When "presenter" is given (the introduction), the first paragraph opens with "<presenter> presents <company '
    'name>", followed by the website in round brackets when the company has one, like an investment bank\'s introduction.\n'
    '- "sources": the ids of the research items you used (for example "r1"); an empty list when you used none.\n'
    'Return ONLY JSON: {"template": "...", "headline": "", "lede": "...", "paragraphs": [], "cards": [{"title": "...", '
    '"text": "..."}], "stats": [{"value": "...", "label": "...", "note": "..."}], "steps": [{"title": "...", "text": '
    '"..."}], "timeline": [{"title": "...", "text": "..."}], "chart": null, "table": null, "takeaway": {"label": "...", '
    '"text": "..."}, "sources": []}.'
)

STORY_SYSTEM = (
    'You are the lead banker planning a Confidential Information Memorandum (CIM) before its pages are written. Decide '
    'the story the document tells a qualified buyer, ONLY from the facts in the request. Rules:\n'
    '- "thesis": two or three sentences, at most 60 words: why this company is worth owning, on its own specific facts '
    '(what it sells, how it earns, what is hard to copy, what a buyer can build on). It must not fit any other company.\n'
    '- "highlights": five to seven {"title": at most 6 words, "evidence": one sentence with the fact that proves it}, '
    'the strongest first.\n'
    '- "messages": for each page in pages, {"<page key>": the one point that page must prove, at most 16 words}. No two '
    'pages make the same point, and each supports the thesis.\n'
    '- Follow industry.emphasis: what buyers of this kind of business look at first.\n'
    '- Messages are headlines a buyer would repeat: the company or a figure is the subject. Never "Management reports..." or the like: the '
    'slides note whose figures they are.\n'
    '- Use only figures, names and dates in the facts, exactly as given; no new calculations. No empty praise.\n'
    + PLAN_EXHIBITS +
    '- Never mention the interview, the financial review, the broker, sources or test data.\n'
    'Return ONLY JSON: {"thesis": "...", "highlights": [{"title": "...", "evidence": "..."}], "messages": {"<page '
    'key>": "..."}, "exhibits": [{"page": "...", "kind": "parts", "title": "...", "unit": "%", "from": "f1", "items": [{"label": "...", '
    '"value": "..."}]}]}.'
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
    r'|\bas an ai\b|language model|placeholder|lorem ipsum|\btbd\b|\btbc\b|\[[^\]]*\]|\{[^}]*\}'
    r'|\bsources?: |\bdemo data\b|\btest (?:data|fixture|scenario)\b|\bsynthetic\b|\bfictional\b|\bsimulated\b|\bpublic profile\b'
    r'|\billustrative\b|\bnot verified\b|\bunverified\b|\b(?:is|are|was|were) (?:not )?(?:offered )?for sale\b', re.I)
# Praise that says nothing about this company (allowed only when the facts use the same words).
HYPE_RE = re.compile(
    r'\b(?:exceptional|unparalleled|world[- ]class|amazing|best[- ]in[- ]class|cutting[- ]edge|state[- ]of[- ]the[- ]art'
    r'|unique opportunity|(?:strong|significant|tremendous|huge|massive|enormous|considerable) (?:growth )?(?:potential|'
    r'opportunity|opportunities|upside)|proven track record|poised (?:for|to)|well[- ]positioned|turnkey)\b', re.I)

# Whose word it is does not belong in a headline: the slide's note says it.
ATTRIBUTION = re.compile(r'\b(?:management|the (?:seller|owner|company|founder)s?|shareholders)\s+(?:reports?|estimates?|identif(?:y|ies)|attributes?|says?|sees?|states?|notes?|indicates?|believes?|cites?)\b'
                         r'|\b(?:reportedly|according to|as reported|per management)\b', re.I)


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


def _digits(value):
    """A figure tile's value in digits when it is only a number in words ("five" is 5)."""
    found = _word_numbers(value) if WORD_NUMBER.fullmatch(value) else ()
    return next(iter(found), value)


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


SITE_BRACKETS = re.compile(r'\[((?:https?://)?[\w-]+(?:\.[\w-]+)+)\](?:\([^)]*\))?')


def _tidy(value):
    """Markdown marks dropped, hyphens made plain; split() also turns non-breaking and narrow spaces into plain ones."""
    text = str(value).translate(PLAIN_HYPHENS).replace('**', '').replace('__', '').replace('`', '')
    text = SITE_BRACKETS.sub(r'(\1)', text)  # a website in square brackets is meant for round ones
    return ' '.join(text.lstrip('#').split())


def _bare(note):
    """A tile's note without brackets around the whole of it."""
    return note[1:-1].strip() if note.startswith('(') and note.endswith(')') and note.count('(') - note[1:-1].count('(') == 1 else note


def _rows(value):
    return value if isinstance(value, list) else []


def parse_reply(text):
    """{'template', 'headline', 'lede', 'modules', 'body', 'sources'} from the writer's JSON: the modules tidied and
    within their limits, and the page text they make (collateral.modules). Raises ValueError when the reply is not the
    expected JSON."""
    from .modules import chart_value, clean, to_text

    data = extract_json(text)
    if not isinstance(data, dict) or not isinstance(data.get('template'), str):
        raise ValueError('expected {"template": "...", "lede": "...", "cards": [...], ...}')
    titled = [[{'title': _tidy(i.get('title') or '').rstrip('.:'), 'text': _tidy(i.get('text') or '')}
               for i in _rows(data.get(key)) if isinstance(i, dict)] for key in ('cards', 'steps')]
    stats = [{'value': _digits(_tidy(i.get('value') or '')), 'label': _tidy(i.get('label') or ''), 'note': _bare(_tidy(i.get('note') or ''))}
             for i in _rows(data.get('stats')) if isinstance(i, dict)]
    table = data.get('table') if isinstance(data.get('table'), dict) else None
    if table:
        table = {'columns': [_tidy(c) for c in _rows(table.get('columns'))],
                 'rows': [[_tidy(c) for c in row] for row in _rows(table.get('rows')) if isinstance(row, list)]}
    timeline = [{'title': _tidy(i.get('title') or ''), 'text': _tidy(i.get('text') or '')}
                for i in _rows(data.get('timeline')) if isinstance(i, dict)]
    chart = data.get('chart') if isinstance(data.get('chart'), dict) else None
    if chart:
        items, unit = [], ''
        for item in _rows(chart.get('items')):
            parsed = chart_value(item.get('value')) if isinstance(item, dict) else None
            if parsed and _tidy(item.get('label') or ''):
                items.append({'label': _tidy(item['label']), 'value': parsed[0]})
                unit = unit or parsed[1]
        chart = {'title': _tidy(chart.get('title') or ''), 'items': items, 'unit': unit}
    takeaway = data.get('takeaway') if isinstance(data.get('takeaway'), dict) else None
    if takeaway:
        takeaway = {'label': _tidy(takeaway.get('label') or '').rstrip(':'), 'text': _tidy(takeaway.get('text') or '')}
    raw = {'paragraphs': [_tidy(p) for p in _rows(data.get('paragraphs')) if isinstance(p, str) and _tidy(p)],
           'cards': titled[0], 'steps': titled[1], 'stats': stats, 'table': table, 'takeaway': takeaway,
           'timeline': timeline, 'chart': chart}
    modules = clean(raw)
    return {'template': data['template'].strip(), 'headline': _tidy(data.get('headline') or '').rstrip('.,;:—–- ').strip(),
            'lede': _tidy(data.get('lede') or '').rstrip('.'), 'raw': raw, 'modules': modules, 'body': to_text(modules),
            'sources': [str(x).strip() for x in _rows(data.get('sources')) if isinstance(x, (str, int)) and not isinstance(x, bool)]}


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


def _count(found, low, high, what):
    if not low <= found <= high:
        return f'give {low} to {high} {what} (the reply has {found})' if low != high else f'give {low} {what}'
    return None


LABEL_ONLY = re.compile(r'[^.!?\n]{1,60}:\s*')  # "Management estimates:": a heading with nothing under it


def label_only(paragraphs):
    """The first paragraph that is only a label, or None."""
    return next((p for p in paragraphs if LABEL_ONLY.fullmatch(p.strip())), None)


def empty_cell(table):
    """(row name, column) of the first empty cell of a table, or None."""
    for row in (table or {}).get('rows') or []:
        for column, cell in zip(table['columns'], row):
            if not str(cell).strip():
                return row[0], column
    return None


def reply_problem(text, material, pictured=False, templates=('grid',), limits=None, presenter='', table=None, page=None):
    """Why a reply cannot be used on the page, or None: the template is one the page allows; each module has the
    number of items its limits ask for, short titles, labels and values; no internal wording; no figure or number that
    is not in the material; and everything fits the slide (the slide builder's own measure)."""
    from .modules import CARD_TEXT, CARD_TITLE, STAT_LABEL, STAT_NOTE, STAT_VALUE, STEP_TEXT, TAKEAWAY_TEXT, readable
    from .deck import fit_problem

    try:
        parsed = parse_reply(text)
    except ValueError as exc:
        return str(exc) or 'not valid JSON'
    template, raw = parsed['template'], parsed['raw']
    lone = label_only(raw['paragraphs'])
    if lone:
        return f'"{lone.strip()}" is only a label: say who estimates what inside the sentence it belongs to, or leave it out'
    if template not in templates:
        return f'"template" must be one of {", ".join(templates)}'
    limit = (limits or {}).get(template, LIMITS.get(template, {}))
    for key, what in (('cards', 'cards'), ('stats', 'stats'), ('steps', 'steps'), ('timeline', 'milestones'),
                      ('paragraphs', 'paragraphs')):
        if key in limit:
            problem = _count(len(raw[key]), limit[key][0], limit[key][1], what)
            if problem:
                return problem
        elif raw[key] and key != 'paragraphs':
            return f'the "{template}" template has no {what}: leave "{key}" empty'
    if template == 'compare':
        reply_table = raw['table'] or {}
        least, most = next((TABLE_ROWS[k] for k, c in PAGE_TABLES.items() if c == table and k in TABLE_ROWS), (2, MAX_TABLE_ROWS))
        if not 2 <= len(reply_table.get('columns') or []) <= max(4, len(table or ())) or not least <= len(reply_table.get('rows') or []) <= most:
            return f'give a "table" of {f"the {len(table)} columns asked for" if table else "2 to 4 columns"} and {least} to {most} rows'
        if table and len(reply_table['columns']) != len(table):
            return f'the table needs exactly the columns {", ".join(table)}'
        if any(len(row) != len(reply_table['columns']) for row in reply_table['rows']):
            return 'every table row needs one cell per column'
        long = next((cell for row in reply_table['rows'] for cell in row if len(cell.split()) > WORDS_PER_CELL + 4), None)
        if long:
            return f'the cell "{long[:60]}..." is too long: use 6 to {WORDS_PER_CELL} words a cell, with the specific fact'
        if any(not row[0].strip() for row in reply_table['rows']):
            return 'every table row needs a first cell'
        gap = empty_cell(reply_table) if table else None
        if gap:
            return f'the cell "{gap[1]}" of "{gap[0]}" is empty: fill every cell from the facts, or leave the row out'
        if table and table[-1] == 'When' and any(row[-1].strip().lower().rstrip('.') not in WHEN_CELLS for row in reply_table['rows']):
            return 'the column "When" takes only Now, Next, Later, Now to next or Next to later'
    if template == 'chart' and (not raw['chart'] or len(raw['chart']['items']) < 2):
        return 'give a "chart" with two or more items, each a label and one figure from the facts'
    for item, most in [(c, CARD_TEXT) for c in raw['cards']] + [(s, STEP_TEXT) for s in raw['steps']]:
        if not item['title']:
            return 'every card and step needs a title'
        if len(item['text']) > most:  # never cut short silently: the writer shortens it
            return f'the card "{item["title"]}" is too long for the slide: at most {most // 6} words'
        if len(item['title']) > CARD_TITLE or len(item['title'].split()) > 8:
            return f'the title "{item["title"]}" is too long: at most 6 words'
    for stat in raw['stats']:
        if not stat['value'] or not stat['label']:
            return 'every stat needs a value and a label'
        if len(stat['value']) > STAT_VALUE or len(stat['label']) > STAT_LABEL:
            return f'the stat "{stat["value"]} {stat["label"]}" is too long: a short figure and a label of at most 4 words'
        if len(stat['note']) > STAT_NOTE:
            return f'the note "{stat["note"]}" is too long: at most {STAT_NOTE} characters (about 11 words)'
    if raw['takeaway'] and len(raw['takeaway']['text']) > TAKEAWAY_TEXT:
        return 'the takeaway is too long for the slide: one sentence of at most 20 words'
    if template == 'chain' and any(len(s['text'].split()) > 11 for s in raw['steps']):
        return 'a step of the "chain" is too long: at most 9 words, opening with its figure'
    said = ATTRIBUTION.search(parsed['lede'])
    if said:
        return f'the lede says "{said.group(0)}": state the point itself, with the company or the figure as its subject'
    if not parsed['lede'] or len(parsed['lede']) > MAX_LEDE:
        return f'give a "lede" of one line, at most {MAX_LEDE} characters (it has {len(parsed["lede"])}): about 16 words'
    headline = parsed['headline']
    if template == 'feature':
        if not headline:
            return 'the headline is empty'
        if len(headline) > MAX_HEADLINE or '\n' in headline:
            return (f'the headline is {len(headline)} characters; it must be one line of at most {MAX_HEADLINE} '
                    f'characters, about {HEADLINE_WORDS} words: shorten it')
        if presenter and not (raw['paragraphs'] or [''])[0].startswith(f'{presenter} presents'):
            return f'the first paragraph must open with "{presenter} presents"'
    whole = '\n'.join([headline, parsed['lede'], readable(parsed['body'])])
    internal = INTERNAL_RE.search(whole)
    if internal:
        return f'internal wording that buyers must not see: "{internal.group(0)}"'
    hype = next((m for m in HYPE_RE.finditer(whole) if m.group(0).lower() not in material.lower()), None)
    if hype:
        return f'empty praise "{hype.group(0)}": state the fact behind it instead'
    extra = unsupported(whole, material)
    if extra:
        return 'figures or numbers that are not in the facts: ' + ', '.join(extra)
    page = {'key': (page or {}).get('key', ''), 'title': (page or {}).get('title', ''), 'template': template, 'lede': parsed['lede'], 'headline': headline if template == 'feature' else '',
            'body': parsed['body'], 'numbered': True, 'blocks': (page or {}).get('blocks') or []}
    return fit_problem(page, pictured)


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
    return [f"{tile['label']} ({tile['note']}): {tile['value'].lstrip('+')}" for tile in _tiles(review, periods, addbacks)]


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


# The limits of each family (template): item counts as (fewest, most), and the words a card or step holds (the slide
# builder checks the fit). Which families a page may use comes from its facts (collateral.selection).
LIMITS = {'grid': {'cards': (3, 6)}, 'stats-cards': {'stats': (3, 4), 'cards': (2, 3)},
          'flow': {'steps': (3, 5), 'cards': (0, 3)}, 'compare': {}, 'photo-cards': {'cards': (2, 3)},
          'feature': {'paragraphs': (1, 1), 'cards': (3, 3), 'stats': (3, 4)}, 'highlights': {'cards': (5, 6), 'stats': (0, 4)},
          'timeline': {'timeline': (3, 6), 'cards': (2, 3)}, 'chart': {'cards': (2, 3)}, 'beside': {'cards': (2, 3)}, 'chain': {'steps': (4, 5)}}
PAGE_LIMITS = {'growth-opportunities': {'highlights': {'cards': (3, 6), 'stats': (0, 3)}},
               'reason-for-sale-transition': {'grid': {'cards': (2, 4)}},
               'key-metrics': {'stats-cards': {'stats': (4, 6), 'cards': (2, 2)}},
               'industry-market': {'beside': {'cards': (1, 2)}}, 'operations-team': {'beside': {'cards': (2, 3)}}}
WORDS_PER_CARD = {'grid': 50, 'stats-cards': 45, 'flow': 30, 'photo-cards': 45, 'compare': 0, 'feature': 24,
                  'highlights': 28, 'timeline': 24, 'chart': 32, 'beside': 30, 'chain': 9}
WORDS_PER_CELL, MAX_TABLE_ROWS = 14, 7
# The columns of a page's comparison table where a buyer expects them (an initiative matrix, a transaction summary).
PAGE_TABLES = {'growth-opportunities': ('Initiative', 'Why it pays', 'Effect on operations', 'Depends on', 'When'),
               'reason-for-sale-transition': ('Consideration', 'Position')}
# How the cells of a set column are written, sent with the request; a page's table may also hold fewer rows than usual.
TABLE_NOTES = {'growth-opportunities': 'Three or four initiatives in order of priority: what earns most for the least change first. Name the other options in the takeaway, labelled "Further options". "Why it pays": the fact about this business that makes it worth doing, with its '
                                       'figure when the facts have one. "Effect on operations": 3 to 8 words on what changes in the business. "Depends on": what must be in place '
                                       'first, from the facts, or empty. "When": only Now, Next, Later, Now to next or Next to later: the order the dependencies suggest, never a date.'}
TABLE_ROWS = {'growth-opportunities': (3, 4)}
WHEN_CELLS = ('now', 'next', 'later', 'now to next', 'next to later')
NUMBERED = {'investment-highlights', 'growth-opportunities'}


def templates_for(page, pictured, answers=(), previous=None, used=None):
    """The families the page may use, best fit first: the plan's own choice when it has one, otherwise from its facts."""
    if page.get('families') and not pictured:
        return tuple(page['families'])
    from .selection import families_for

    return families_for(page.get('key') or '', answers, previous, used, pictured)


def limits_for(page, template):
    key = (page.get('key') or '').removesuffix('-more')
    return {**LIMITS.get(template, {}), **PAGE_LIMITS.get(key, {}).get(template, {})}


def page_request(page, answers, company, figures, research, written, pictured, presenter='', templates=None, story=None,
                 playbook=None):
    """(prompt, material, refs) for one page: refs maps r1.. to research finding ids. `story` is the CIM's storyline
    ({thesis, messages}), `playbook` its industry's (collateral.playbooks)."""
    key = page['key']
    templates = templates or templates_for(page, pictured, answers)
    story, playbook = story or {}, playbook or {}
    payload = {'page': {'title': page['title'], 'section': page.get('section', ''), 'templates': list(templates),
                        'limits': {t: {**{k: list(v) for k, v in limits_for(page, t).items()},
                                       **({'wordsPerCard': WORDS_PER_CARD[t]} if WORDS_PER_CARD.get(t) else {}),
                                       **({'rows': list(TABLE_ROWS.get(key, (2, MAX_TABLE_ROWS))), 'wordsPerCell': WORDS_PER_CELL} if t == 'compare' else {})}
                                   for t in templates}},
               'company': company}
    from .playbooks import focus_for

    focus = page.get('focus') or PAGE_FOCUS.get(key) or focus_for(playbook, key)
    if focus:
        payload['page']['focus'] = focus
    message = (story.get('messages') or {}).get(key)
    if message:
        payload['page']['message'] = message
    if shown(page):
        payload['page']['exhibits'] = shown(page)
    if 'compare' in templates and PAGE_TABLES.get(key):
        payload['page']['table'] = {'columns': list(PAGE_TABLES[key]), **({'how': TABLE_NOTES[key]} if key in TABLE_NOTES else {})}
    if playbook:
        payload['industry'] = {'name': playbook['name'], 'emphasis': playbook['emphasis'], 'kpis': playbook['kpis']}
    if story.get('thesis'):
        if written:
            used = [p['label'] for p in written if p.get('label')]
            if used:
                payload['page']['usedLabels'] = used
        payload['story'] = {'thesis': story['thesis'],
                            **({'highlights': story['highlights']} if key == 'investment-highlights' else {})}
    if key == EXECUTIVE and presenter:
        payload['presenter'] = presenter
    facts = facts_of(answers)[:MAX_FACTS]
    if key == EXECUTIVE:
        facts += [{'question': label, 'answer': value} for label, value in page.get('snapshot') or []]
    if facts:
        payload['facts'] = facts
    if key in FIGURE_PAGES and figures:
        payload['figures'] = figures
    topics = RESEARCH_TOPICS.get(key.removesuffix('-more'), ('industry',) if page.get('kind') == 'industry' else ())
    if key == 'customers-market' and not (research.get('industry') or research.get('market')):
        topics = ('customers',)  # with no Industry & Market page, what buyers want belongs here
    items = list(dict.fromkeys(item for topic in topics for item in research.get(topic, [])))
    refs = {f'r{n}': str(item.id) for n, item in enumerate(items, start=1)}
    if items:
        payload['research'] = [{'id': ref, 'text': ' '.join(item.statement.split())} for ref, item in zip(refs, items)]
    if key == EXECUTIVE and written:
        payload['pages'] = [{k: v for k, v in p.items() if k != 'label'} for p in written]
    told = [story.get('thesis', ''), *(f"{h['title']} {h['evidence']}" for h in story.get('highlights') or [])] \
        if story.get('thesis') else []
    material = '\n'.join([*company.values(), *(f"{f['question']} {f['answer']}" for f in facts), *told,
                          *payload.get('figures', []), *(r['text'] for r in payload.get('research', [])),
                          *(f"{p['title']}: {p['headline']}. {p['text']}" for p in payload.get('pages', []))])
    prompt = 'Write this CIM page from its facts.\n' + json.dumps(payload, ensure_ascii=False)
    return prompt, material, refs


def story_problem(text, keys, material):
    """Why a storyline cannot be used, or None: its shape, no internal wording or empty praise, and no figure that is
    not in the facts."""
    try:
        data = extract_json(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, dict) or not isinstance(data.get('thesis'), str) or not data['thesis'].strip():
        return 'expected {"thesis": "...", "highlights": [...], "messages": {...}}'
    if len(data['thesis'].split()) > 80:
        return 'the thesis is too long: at most 60 words'
    highlights = [h for h in _rows(data.get('highlights')) if isinstance(h, dict) and _tidy(h.get('title') or '')]
    if not 3 <= len(highlights) <= 8:
        return 'give five to seven highlights, each {"title", "evidence"}'
    messages = data.get('messages') if isinstance(data.get('messages'), dict) else {}
    unknown = [k for k in messages if k not in keys]
    if unknown:
        return f'messages must use the page keys given (not "{unknown[0]}")'
    whole = '\n'.join([data['thesis'], *(f"{h['title']}: {h.get('evidence') or ''}" for h in highlights),
                       *(str(m) for m in messages.values())])
    internal = INTERNAL_RE.search(whole)
    if internal:
        return f'internal wording that buyers must not see: "{internal.group(0)}"'
    hype = next((m for m in HYPE_RE.finditer(whole) if m.group(0).lower() not in material.lower()), None)
    if hype:
        return f'empty praise "{hype.group(0)}": state the fact behind it instead'
    extra = unsupported(whole, material)
    return 'figures or numbers that are not in the facts: ' + ', '.join(extra) if extra else None


STORY_FACTS, STORY_CHARS = 12, 260  # per page: enough for the thesis, short enough to stay cheap


def storyline(deal, job, pages, answers, company, figures, research, playbook):
    """The CIM's story ({'thesis', 'highlights', 'messages': {page key: message}}), or {} when the AI could not give a
    usable one (the pages are then written without it)."""
    listed = [p for p in pages if narrative(p)]
    facts = []
    for page in listed:
        for answer in answers.get(page['key'], [])[:STORY_FACTS]:
            facts += [{'id': f'f{len(facts) + n}', 'page': page['key'], **fact} for n, fact in enumerate(facts_of([answer], STORY_CHARS), start=1)]
    statements = [' '.join(item.statement.split())[:STORY_CHARS] for items in research.values() for item in items][:12]
    payload = {'company': company, 'industry': {k: playbook[k] for k in ('name', 'emphasis', 'kpis')},
               'figures': figures, 'facts': facts, 'research': statements,
               'pages': [{'key': p['key'], 'title': p['title'], **({'exhibits': shown(p)} if shown(p) else {})} for p in listed]}
    material = '\n'.join([*company.values(), *figures, *(f"{f['question']} {f['answer']}" for f in facts), *statements])
    keys = {p['key'] for p in listed}
    try:
        text = ai_complete(STORY_KIND, 'Plan the story of this CIM.\n' + json.dumps(payload, ensure_ascii=False),
                           system=STORY_SYSTEM, deal=deal, job=job, agent='writer', confidential=True,
                           validate=lambda reply: story_problem(reply, keys, material))
    except AiRejected:
        return {}
    data = extract_json(text)
    return {'thesis': _tidy(data['thesis']),
            'highlights': [{'title': _tidy(h['title']), 'evidence': _tidy(h.get('evidence') or '')}
                           for h in data['highlights'] if isinstance(h, dict) and h.get('title')][:7],
            'messages': {k: _tidy(v) for k, v in (data.get('messages') or {}).items() if k in keys and _tidy(v) and not ATTRIBUTION.search(_tidy(v))},
            'exhibits': [e for e in data.get('exhibits') or [] if isinstance(e, dict)] if isinstance(data.get('exhibits'), list) else [], 'facts': {f['id']: f for f in facts}}


def write_page(deal, job, page, answers, company, figures, research, written, pictured, templates=None, story=None,
               playbook=None):
    """The page composed by the writer: its template, lede (and headline on the introduction), the modules in its text,
    and the research it cites. Raises AiRejected / AiBlocked when it could not."""
    from .composition import sources_note
    from deals.models import ResearchItem

    presenter = deal.organization.name if page['key'] == EXECUTIVE else ''
    templates = templates or templates_for(page, pictured, answers)
    prompt, material, refs = page_request(page, answers, company, figures, research, written, pictured, presenter,
                                          templates, story, playbook)
    if presenter:
        material = f'{presenter}\n{material}'
    kind = KEY_KIND if page['key'] in KEY_PAGES else KIND
    table = PAGE_TABLES.get(page['key']) if 'compare' in templates else None
    text = ai_complete(kind, prompt, system=SYSTEM, deal=deal, job=job, agent='writer', confidential=True,
                       validate=lambda reply: reply_problem(reply, material, pictured, templates,
                                                            {t: limits_for(page, t) for t in templates}, presenter, table, page))
    parsed = parse_reply(text)
    page = {k: v for k, v in page.items() if k not in ('points', 'headline', 'focus', 'families')}
    page.update(template=parsed['template'], lede=parsed['lede'], body=parsed['body'])
    if parsed['template'] == 'feature':
        page['headline'] = parsed['headline']
    if page['key'].removesuffix('-more') in NUMBERED:
        page['numbered'] = True
    if any(f.get('status') == 'unverified' for f in facts_of(answers)):
        page['estimates'] = True
    cited = list(dict.fromkeys(refs[s] for s in parsed['sources'] if s in refs))
    page.pop('research_item_ids', None)
    page.pop('sources_note', None) if page['key'] != 'industry-market' else None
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
    from .cim import CimError, draft_pages, latest, save_pages
    from .composition import compose
    from .playbooks import playbook_for

    deal = job.deal
    _progress(job, step='outline')
    plan = compose(deal)
    pages = draft_pages(plan)
    answers = {p['key']: p.get('answers') or [] for p in plan['pages'] if p.get('key')}
    focus = {p['key']: p['focus'] for p in plan['pages'] if p.get('key') and p.get('focus')}
    families = {p['key']: p['families'] for p in plan['pages'] if p.get('key') and p.get('families')}
    order = [i for i, p in enumerate(pages) if narrative(p) and p['key'] != EXECUTIVE]
    order += [i for i, p in enumerate(pages) if narrative(p) and p['key'] == EXECUTIVE]
    try:  # the cover and a few text pages get pictures when the broker has placed none (D79)
        from .autopicture import choose_pictures, website_pictures

        website_pictures(deal, pages)  # the company's own, from its website, when the broker uploaded none (D91)
        choose_pictures(deal, pages, job)
    except Exception:  # noqa: BLE001 - pictures never stop the CIM
        import logging

        logging.getLogger(__name__).exception('CIM pictures for deal %s were not chosen', deal.id)
    pictured = set(cim_images.placed(deal, pages)['pages'])
    company, figures, research = _company(deal), key_figures(deal), _research(deal)
    playbook = playbook_for(deal, [a['answer'] for found in answers.values() for a in found])
    from .cim import with_exhibits
    from .content_plan import add_proposals, families as beside

    pages = with_exhibits(pages, deal.interviews.order_by('-created_at').first(), deal)  # before the text: a page explains the exhibits it has
    story, refused = {}, []
    if order:
        _progress(job, step='storyline', page='')
        try:
            story = storyline(deal, job, pages, answers, company, figures, research, playbook)
            pages, refused = add_proposals(pages, story.pop('exhibits', []), story.pop('facts', {}))
        except AiBlocked:
            pass  # the pages meet the same block below and keep their drafts
    written, summaries, kept, stopped = [], [], {}, None
    family_before, used = {}, {}
    _progress(job, step='writing', done=0, total=len(order), page='')
    for done, index in enumerate(order):
        page = pages[index]
        if stopped:
            kept[index] = stopped
            continue
        _progress(job, done=done, page=page['title'])
        section = page.get('section') or ''
        found = answers.get(page['key'], [])
        templates = beside(page) or templates_for({**page, 'families': families.get(page['key'])}, index + 1 in pictured, found, family_before.get(section), used.get(section, {}))
        try:
            def write(templates):
                return write_page(deal, job, {**page, 'focus': focus.get(page['key'])}, found, company, figures, research, summaries, index + 1 in pictured, templates, story, playbook)
            try:
                pages[index] = write(templates)
            except AiRejected:
                if templates != beside(page):
                    raise
                # text that cannot stand beside the page's charts goes on a slide of its own, and the charts follow it
                pages[index] = write(templates_for({**page, 'families': families.get(page['key'])}, index + 1 in pictured, found, family_before.get(section), used.get(section, {})))
            family = pages[index]['template']
            family_before[section] = family
            used.setdefault(section, {})[family] = used.get(section, {}).get(family, 0) + 1
        except AiRejected as exc:  # this page's replies could not be used: keep its draft, write the others
            kept[index] = f'its replies did not pass the checks ({_reason(exc)})'
            continue
        except AiBlocked as exc:  # the AI cannot run now (rate limit, budget, set-up): keep the remaining drafts
            stopped = f'the AI stopped ({_reason(exc)})'
            kept[index] = stopped
            continue
        written.append(page['key'])
        summaries.append({'title': page['title'], 'headline': pages[index].get('headline') or pages[index].get('lede') or '',
                          'text': readable(pages[index]['body'])[:600],
                          'label': (from_text(pages[index]['body'])['takeaway'] or {}).get('label', '')})
    _progress(job, step='saving', done=len(order), page='')
    before = latest(deal)
    try:
        cim = save_pages(deal, pages, None, notes)
    except CimError as exc:
        raise JobFailed(str(exc))
    _report(cim, pages, kept)
    message = (f'The AI writer wrote {len(written)} of {len(order)} pages.' if order else 'There were no pages to write.')
    return {**job.checkpoint, 'step': 'done', 'story': story, 'exhibitsRefused': refused, 'playbook': playbook['key'], 'written': written, 'kept': [pages[i]['key'] for i in kept],
            'cim': str(cim.id), 'version': cim.number, 'message': message,
            'unchanged': before is not None and before.id == cim.id}  # the same inputs gave the same pages: no new version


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
    version, unchanged, targetMinutes}. state: off (never ran), queued, running, done, blocked or failed. The 15-minute clock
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
            'message': message, 'version': checkpoint.get('version'), 'unchanged': bool(checkpoint.get('unchanged')),
            'targetMinutes': TARGET_MINUTES}
