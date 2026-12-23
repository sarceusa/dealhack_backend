"""Rule-based CIM page composition (prototype G1.6.2 "dynamic page composition with reasons").

The topics and their keywords, which answers a buyer may read, and the draft text of a topic page. The outline
itself (which pages, in which sections, and why each is in or out) is collateral.outline. No AI writes or invents
anything here; the broker edits every page before approval.
"""
import re

from .facts import fact

MAX_ANSWERS_PER_PAGE = 8
MAX_ANSWER_CHARS = 600

# (title, keywords matched against question prompts and section titles)
REQUIRED = [
    ('Executive Summary', ()),
    ('Business Overview', ('overview', 'history', 'founded', 'describe the business', 'age of business', 'original owner',
                           'moat', 'value proposition', 'shareholder', 'seasonality', 'make money', 'revenue model', 'what makes')),
    ('Products & Services', ('product', 'service', 'offer', 'sku', 'catalog')),
    ('Customers & Market', ('customer', 'client', 'market', 'competitor', 'competition', 'demographic', 'average order value',
                            'repeat order', 'churn', 'lifetime value', 'recurring revenue', 'subscription revenue', 'star rating',
                            'patient', 'referral', 'retention')),
    ('Operations & Team', ('employee', 'staff', 'contractor', 'team', 'operation', 'hours', 'process', 'role', 'primary tasks',
                           'facilit')),
    ('Financial Summary', ()),
    ('Growth Opportunities', ('growth', 'opportunit', 'expand', 'improve', 'untapped', 'potential')),
    ('Reason for Sale & Transition', ('selling', 'reason', 'transition', 'training', 'support after', 'non-compete', 'offered for sale',
                                      'transferred to a buyer', 'after closing', 'special skills a buyer')),
]
OPTIONAL = [
    ('Marketing & Traffic', ('marketing', 'traffic', 'seo', 'advertis', 'social media', 'email list', 'ppc')),
    ('Suppliers & Inventory', ('supplier', 'inventory', 'manufactur', 'vendor', 'sourcing', 'warehouse')),
    ('Technology & Platforms', ('platform', 'software', 'technology', 'hosting', 'tech stack', 'app ')),
    ('Intellectual Property', ('trademark', 'patent', 'copyright', 'intellectual property', 'brand name')),
    ('Legal & Compliance', ('legal', 'licen', 'compliance', 'lawsuit', 'litigation', 'regulat')),
]
INDUSTRY = {
    'E-commerce': [('Sales Channels & Fulfillment', ('channel', 'shopify', 'fulfil', 'shipping', 'return', 'marketplace'))],
    'Amazon': [('Amazon Account Health & Listings', ('amazon', 'asin', 'listing', 'seller central', 'fba', 'account health'))],
    'SaaS': [('Subscription Metrics', ('subscription', 'churn', 'mrr', 'arr', 'recurring', 'plan', 'trial'))],
    'Agency': [('Client Contracts & Delivery', ('contract', 'retainer', 'client', 'deliver', 'project'))],
    'Wholesale': [('Accounts & Distribution', ('account', 'distribut', 'wholesale', 'retailer', 'order'))],
    'Services': [('Service Delivery & Contracts', ('contract', 'deliver', 'booking', 'recurring', 'client'))],
    'Manufacturing': [('Production & Capacity', ('production', 'capacity', 'equipment', 'facility', 'manufactur'))],
}


def buyer_ready(question):
    """An answer a buyer may read: confirmed by the seller, or written by the seller. Suggestions (an AI draft or a
    broker prefill the seller has not confirmed) never reach the CIM."""
    if question.answer_state == 'confirmed':
        return True
    return question.answer_state == 'prefilled' and (question.prefill_source or '').startswith('Seller')


def _answered(interview):
    from interviews.blocks import answerable, tabular

    if interview is None:
        return []
    rows = []
    for q in interview.questions.all():
        answer = (q.answer or '').strip()
        # A table or chart answer is JSON rows, not prose: it is shown as a table in the appendix (B3), never as text.
        if not answerable(q.kind) or tabular(q.kind) or not answer or not buyer_ready(q):
            continue
        rows.append({'prompt': q.prompt, 'section': q.section_title, 'answer': answer, 'confirmed': q.answer_state == 'confirmed'})
    return rows


def page_key(title):
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:60]


def _bullets(rows):
    """The draft text of a topic page: one bullet per answer. The question is not repeated: the page's title names the
    topic, and an interview question ("Describe the business and its history: ...") is not text for buyers."""
    lines = []
    for row in rows[:MAX_ANSWERS_PER_PAGE]:
        found = fact(row.get('prompt'), row['answer'], MAX_ANSWER_CHARS)  # an importer's label and its caveats are no text for a buyer
        if found:
            lines.append(f"• {found['answer']}")
    return '\n'.join(lines)


def _money(value):
    return f'${value:,.0f}' if value is not None else 'not entered'


def _article(word):
    """'an' before a vowel sound by its first letter (an E-commerce business), otherwise 'a'."""
    return 'an' if str(word or '').strip()[:1].lower() in 'aeiou' and str(word or '').strip() else 'a'


def _summary_body(deal):
    from deals.fathom import clean_summary

    description = clean_summary(deal.description) if re.search(r'\]\(|fathom\.video|\\[^\w\s]|^#', deal.description or '', re.M) \
        else ' '.join((deal.description or '').split())
    if description and description[-1] not in '.!?':
        description += '.'
    known = (deal.industry or '').strip() and deal.industry.strip().lower() != 'other'
    opener = f'{deal.company_name} is {_article(deal.industry)} {deal.industry} business. ' if known else ''
    parts = [f'{opener}{description}'.strip()]
    if deal.website:
        parts.append(f'Website: {deal.website}.')
    if deal.price_type == 'open':
        parts.append('Price: open to offers.')
    elif deal.asking_price:
        parts.append(f'Asking price: {_money(deal.asking_price)}.')
    return ' '.join(parts)


def sources_note(items, limit=4):
    """'Sources: a.com; b.org' from research findings' addresses (the site names, www. left out), for the page's
    footnote; '' when none has an address."""
    from urllib.parse import urlsplit

    hosts = []
    for item in items:
        host = (urlsplit(str(getattr(item, 'source_url', '') or '')).hostname or '').removeprefix('www.')
        if host and host not in hosts:
            hosts.append(host)
    return f"Sources: {'; '.join(hosts[:limit])}" if hosts else ''


def compose(deal):
    """The CIM outline (collateral.outline): {'pages': [{key, title, section, layout, body, blocks?, kind, reason,
    sources}], 'excluded': [{title, kind, reason}]}"""
    from .outline import build

    return build(deal)


def outline_text(deal, cim=None):
    """The CIM outline as plain text, by section: the latest CIM version's pages (with the slide each starts on), or
    the composed draft when there is none."""
    lines = [f'{deal.company_name} ({deal.code}) — CIM outline', '']
    from .pptx_builder import page_text

    if cim is not None:
        lines.append(f'Version {cim.number} · {cim.status}')
        pages = [{**p, 'body': page_text(p), 'reason': ''} for p in cim.pages]
    else:
        lines.append('Draft composition (no CIM version saved yet)')
        pages = [{**p, 'body': page_text(p)} for p in compose(deal)['pages']]
    section = None
    for number, page in enumerate(pages, start=1):
        if page.get('section') and page['section'] != section:
            section = page['section']
            lines += ['', section.upper()]
        lines.append('')
        slide = f" (slide {page['slide'] + 1})" if isinstance(page.get('slide'), int) else ''
        lines.append(f"Page {number}{slide}: {page.get('title', '')}")
        if page.get('reason'):
            lines.append(f"  Why: {page['reason']}")
        for body_line in (page.get('body') or '').splitlines():
            lines.append(f'  {body_line}')
    return '\n'.join(lines) + '\n'
