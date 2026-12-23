"""Which layout family each narrative page uses (D88): chosen from what the page's facts are, not from habit.

signals() reads the page's facts: dated events (a timeline), shares that add up to about 100% (a mix chart), a process
in order (a flow), competitors or alternatives (a comparison), many figures (figure tiles). families_for() turns them
into the ordered list of families the writer may use (the first is the best fit), and keeps the deck varied: a page does
not repeat the family of the page before it, and one family is used at most MAX_PER_SECTION times in a section."""
import re

from .facts import facts_of

MAX_FAMILIES = 3
MAX_PER_SECTION = 3
YEAR = re.compile(r'\b(?:19[89]\d|20[0-4]\d)\b')
EVENT = re.compile(r'\b(found\w*|launch\w*|open\w*|mov(?:ed|ing)|acquir\w*|introduc\w*|start\w*|expand\w*|incorporat\w*|'
                   r'establish\w*|rebrand\w*|built|added|hired|relocat\w*)\b', re.I)
PERCENT = re.compile(r'(\d{1,3}(?:\.\d+)?)\s?%')
PROCESS = re.compile(r'\b(steps?|process|then|next|after that|onboard\w*|ship\w*|pack\w*|pick\w*|fulfil\w*|deliver\w*|'
                     r'reorder\w*|quality[- ]check\w*|produce|production|handoff|follow[- ]up)\b', re.I)
VERSUS = re.compile(r'\b(competitors?|alternatives?|compared? (?:to|with)|versus|vs\.?|unlike|differentiat\w*|rivals?)\b', re.I)
FIGURE = re.compile(r'\d')

# The families each page's subject allows, best general fit first; signals move better-fitting ones to the front.
BASE = {
    'executive-summary': ('feature',), 'investment-highlights': ('highlights',), 'key-metrics': ('stats-cards',),
    'business-overview': ('flow', 'stats-cards', 'grid'), 'products-services': ('grid', 'compare', 'stats-cards'),
    'customers-market': ('stats-cards', 'compare', 'grid'), 'marketing-traffic': ('stats-cards', 'flow', 'grid'),
    'operations-team': ('flow', 'stats-cards', 'grid'), 'suppliers-inventory': ('flow', 'compare', 'grid'),
    'technology-platforms': ('grid', 'compare'), 'intellectual-property': ('compare', 'grid'),
    'legal-compliance': ('grid', 'compare'), 'industry-market': ('stats-cards', 'grid'),
    'growth-opportunities': ('compare', 'highlights'), 'reason-for-sale-transition': ('compare', 'grid'),
    'further-business-details': ('grid', 'compare'),
}
DEFAULT = ('grid', 'stats-cards', 'compare')
TABLED = {'growth-opportunities', 'reason-for-sale-transition'}  # their table has set columns (writer.PAGE_TABLES)
FIXED = {'executive-summary', 'investment-highlights', 'key-metrics'}  # these pages have one family of their own


def _mix(answers):
    """True when one answer gives two to eight shares that add up to about 100%."""
    for answer in answers:
        shares = [float(p) for p in PERCENT.findall(answer)]
        # (a split that is nearly all one part says nothing as a chart)
        if 2 <= len(shares) <= 8 and 95 <= sum(shares) <= 105 and max(shares) <= 80:
            return True
    return False


def signals(answers):
    """{'timeline', 'chart', 'flow', 'compare', 'figures'}: what the facts of a page are ([{'question', 'answer'}])."""
    answers = facts_of(answers)
    texts = [f"{a.get('question', '')} {a.get('answer', '')}" for a in answers]
    replies = [str(a.get('answer', '')) for a in answers]
    whole = ' '.join(replies)
    years = {y for reply in replies if EVENT.search(reply) for y in YEAR.findall(reply)}
    return {'timeline': len(years) >= 3,
            'chart': _mix(replies),
            'flow': len({m.group(0).lower() for m in PROCESS.finditer(whole)}) >= 3,
            'compare': any(VERSUS.search(t) for t in texts),
            'figures': sum(1 for reply in replies if FIGURE.search(reply)) >= 3}


def families_for(page_key, answers, previous=None, used=None, pictured=False):
    """The families (templates) the page may use, best first. `previous`: the family of the page before it; `used`:
    {family: times used in this section}."""
    key = page_key.removesuffix('-more')
    if key in FIXED:
        return BASE[key]
    if pictured:  # a page with a picture of the company sits beside its picture
        return ('photo-cards',)
    found = signals(answers)
    base = BASE.get(key, DEFAULT)
    wanted = [name for name in ('chart', 'timeline', 'flow', 'compare') if found[name] and (name in base or name in ('chart', 'timeline'))]
    order = list(dict.fromkeys(wanted + list(base)))
    if not found['flow']:  # a flow needs a process to draw
        order = [name for name in order if name != 'flow'] or ['grid']
    if not found['figures']:  # figure tiles need figures
        order = [name for name in order if name != 'stats-cards'] or ['grid']
    if not found['compare'] and len(answers) < 4 and key not in TABLED:  # a table needs rows
        order = [name for name in order if name != 'compare'] or ['grid']
    if 'grid' not in order:
        order.append('grid')
    allowed = [name for name in order if name != previous and (used or {}).get(name, 0) < MAX_PER_SECTION]
    if not allowed:
        allowed = [name for name in order if name != previous] or order
    return tuple(allowed[:MAX_FAMILIES])
