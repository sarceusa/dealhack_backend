"""The CIM's content plan (D91): what each page proves and with which exhibit, decided before a page is written.

The exhibits the answers hold in a known form are found by rule (collateral.datasets). Every company also has facts worth
drawing that no rule expects: its history, a fleet by type, contracts by length. The storyline call may propose those, each
with the fact its figures come from. Code keeps a proposal only when every figure is written in that fact, its labels are
about that fact, shares add up, and the page does not show the same figures already. A proposal that fails is dropped: the
page is then written without it. The AI never draws, calculates or places anything."""
import re

from . import datasets

KINDS = {'parts': 'parts', 'bars': 'bars', 'history': 'history'}
MAX_PER_PAGE = 3  # exhibits a page shows at a readable size
MAX_PROPOSALS = 8
WORD = re.compile(r'[a-z][a-z-]{2,}')
YEAR = re.compile(r'\b(?:19|20)\d\d\b')
NOTE = {'parts': datasets.MANAGEMENT, 'bars': datasets.MANAGEMENT, 'history': ''}

INSTRUCTIONS = (
    '- "exhibits": up to six charts that would prove a page\'s message better than words, only where facts hold the figures. Do not '
    'propose what a page already has (page.exhibits). Each: {"page": a page key, "kind": "parts" (shares of one whole that add up to 100%), '
    '"bars" (two to eight amounts of the same thing in one unit) or "history" (three to seven dated milestones), "title": what it shows, at '
    'most 8 words, "unit": "%", "USD" or a short word, "from": the id of the ONE fact that holds all its figures, "items": [{"label": at most '
    '4 words, "value": the number as the fact writes it}] or for history [{"when": "2016", "text": at most 9 words}]}. No calculations, no '
    'figures from two facts. An empty list is a good answer.\n')


def stems(text):
    return {w[:5] for w in WORD.findall(str(text or '').lower())}


def _number(value):
    match = re.search(r'\d[\d,]*(?:\.\d+)?', str(value))
    return float(match.group(0).replace(',', '')) if match else None


def _numbers(text):
    return {float(n.replace(',', '')) for n in re.findall(r'\d[\d,]*(?:\.\d+)?', str(text or ''))}


def _values(block):
    data = block.get('data') or {}
    return {v for row in data.get('items') or data.get('rows') or [] for v in row.values() if isinstance(v, (int, float))}


def proposal(row, facts, pages):
    """(page key, exhibit block) of one proposed exhibit, or a reason (text) why it is not used."""
    if not isinstance(row, dict) or row.get('kind') not in KINDS:
        return 'not an exhibit of a known kind'
    page, fact = pages.get(row.get('page')), facts.get(row.get('from'))
    if page is None or fact is None:
        return 'no such page or fact'
    text, kind = fact['answer'], row['kind']
    title = ' '.join(str(row.get('title') or '').split())[:80]
    if not title or len(title.split()) > 12:
        return 'its title is missing or too long'
    items, about = [], stems(f"{fact['question']} {text}")
    if kind == 'history':
        for item in row.get('items') or []:
            when, what = str(item.get('when') or '').strip(), ' '.join(str(item.get('text') or '').split())
            if not YEAR.fullmatch(when) or when not in text or not what or len(what.split()) > 14:
                return 'a milestone without its year in the fact'
            words = stems(what)
            if words and len(words & about) / len(words) < 0.5 or not _numbers(what) <= _numbers(text):
                return 'a milestone the fact does not state'
            items.append({'when': when, 'text': what[:120]})
        items.sort(key=lambda i: i['when'])
        data = {'items': items}
    else:
        for item in row.get('items') or []:
            label, value = ' '.join(str(item.get('label') or '').split())[:60], _number(item.get('value'))
            if not label or value is None or value not in _numbers(text):
                return 'a figure that is not in the fact'
            if stems(label) and not stems(label) & about:
                return 'a label the fact does not name'
            items.append({'label': label, 'value': int(value) if value == int(value) else value})
        data = {'items': items, 'unit': str(row.get('unit') or '')[:20]}
    if kind == 'parts' and len(items) < 3:  # two parts of a whole are said in a sentence, not drawn on a page
        return 'two parts are no chart'
    problem = datasets.check(KINDS[kind], data)
    if problem:
        return problem
    blocks = [b for b in page.get('blocks') or [] if b.get('type') == 'exhibit']
    if len(blocks) >= MAX_PER_PAGE or any(b['role'] == KINDS[kind] for b in blocks):
        return 'the page has its exhibits'
    found = datasets.block(KINDS[kind], title, data, NOTE[kind])
    if kind != 'history' and any(_values(found) <= _values(b) for p in pages.values() for b in p.get('blocks') or [] if b.get('type') == 'exhibit'):
        return 'these figures are already shown'
    return row['page'], found


def add_proposals(pages, rows, facts):
    """(the pages with the usable proposals on them, [why each of the others was not used])."""
    out = [dict(p) for p in pages]
    by_key, refused = {p['key']: p for p in out if p.get('key')}, []
    for row in (rows if isinstance(rows, list) else [])[:MAX_PROPOSALS]:
        found = proposal(row, facts, by_key)
        if isinstance(found, str):
            refused.append(found)
            continue
        key, block = found
        by_key[key]['blocks'] = [*(by_key[key].get('blocks') or []), block]
    return out, refused


# ---- what the writer is told -------------------------------------------------------------------------------------------------

def shown(page):
    """The page's exhibits in words, for its writer: the text explains them instead of repeating them."""
    return [' | '.join(datasets.lines(b)[:9])[:420] for b in page.get('blocks') or [] if b.get('type') == 'exhibit']


def families(page):
    """The templates of a page that shows exhibits: the steps of the business over its channel table, or a few short points
    beside the charts. None for a page without exhibits."""
    roles = {b['role'] for b in page.get('blocks') or [] if b.get('type') == 'exhibit'} - {'capacity', 'recurring', 'supplier'}
    if not roles:
        return None
    return ('chain',) if page.get('key') == 'business-overview' and 'channels' in roles else ('beside',)
