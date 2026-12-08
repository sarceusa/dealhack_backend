"""Rule-based CIM page composition (prototype G1.6.2 "dynamic page composition with reasons").

Every CIM gets the required pages. Optional pages are included only when the Seller Interview has answers on the
topic, and industry pages when the deal's business type calls for them. Each page records why it is there (or,
for an optional or industry page, why it was left out). Page bodies are drafts assembled from the broker intake,
the interview answers and the approved financial review. No AI writes or invents anything: a page with no source
material says so, and the broker edits every page before approval.
"""
import re

from deals.financials import current_review, period_key, period_name, review_rows

MAX_ANSWERS_PER_PAGE = 8
MAX_ANSWER_CHARS = 600

# (title, keywords matched against question prompts and section titles)
REQUIRED = [
    ('Executive Summary', ()),
    ('Business Overview', ('overview', 'history', 'founded', 'describe the business', 'age of business', 'original owner')),
    ('Products & Services', ('product', 'service', 'offer', 'sku', 'catalog')),
    ('Customers & Market', ('customer', 'client', 'market', 'competitor', 'competition', 'demographic')),
    ('Operations & Team', ('employee', 'staff', 'contractor', 'team', 'operation', 'hours', 'process', 'role')),
    ('Financial Summary', ()),
    ('Growth Opportunities', ('growth', 'opportunit', 'expand', 'improve', 'untapped', 'potential')),
    ('Reason for Sale & Transition', ('selling', 'reason', 'transition', 'training', 'support after')),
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


def _answered(interview):
    if interview is None:
        return []
    rows = []
    for q in interview.questions.all():
        answer = (q.answer or '').strip()
        if q.kind == 'note' or q.answer_state == 'not_applicable' or not answer:
            continue
        rows.append({'prompt': q.prompt, 'section': q.section_title, 'answer': answer, 'confirmed': q.answer_state == 'confirmed'})
    return rows


def _matches(rows, keywords):
    found = []
    for row in rows:
        haystack = f"{row['prompt']} {row['section']}".lower()
        if any(k in haystack for k in keywords):
            found.append(row)
    return found


def _bullets(rows):
    lines = []
    for row in rows[:MAX_ANSWERS_PER_PAGE]:
        answer = re.sub(r'\s+', ' ', row['answer'])[:MAX_ANSWER_CHARS]
        lines.append(f"• {row['prompt'].rstrip('?: ')}: {answer}")
    return '\n'.join(lines)


def _money(value):
    return f'${value:,.0f}' if value is not None else 'not entered'


def _financial_body(deal):
    review = current_review(deal)
    rows = sorted(review_rows(review), key=lambda r: period_key(r['year'])) if review else []
    if not rows:
        return 'No financial figures are entered yet.', 0
    lines = [f"• {period_name(r)}: revenue {_money(r['revenue'])}, SDE {_money(r['sde'])}, EBITDA {_money(r['ebitda'])}" for r in rows]
    status = 'approved' if review.approved_at else 'not yet approved'
    lines.append(f'Financial review version {review.version} ({status}); figures in {review.currency}.')
    return '\n'.join(lines), len(rows)


def _article(word):
    """'an' before a vowel sound by its first letter (an E-commerce business), otherwise 'a'."""
    return 'an' if str(word or '').strip()[:1].lower() in 'aeiou' and str(word or '').strip() else 'a'


def _summary_body(deal, answered):
    parts = [f'{deal.company_name} is {_article(deal.industry)} {deal.industry} business. {deal.description}'.strip()]
    if deal.website:
        parts.append(f'Website: {deal.website}.')
    if deal.price_type == 'open':
        parts.append('Price: open to offers.')
    elif deal.asking_price:
        parts.append(f'Asking price: {_money(deal.asking_price)}.')
    parts.append(f'Seller Interview: {len(answered)} answered questions'
                 f" ({sum(1 for r in answered if r['confirmed'])} confirmed by the seller).")
    return ' '.join(parts)


def compose(deal):
    """{'pages': [{title, body, kind, reason, sources}], 'excluded': [{title, kind, reason}]}"""
    interview = deal.interviews.order_by('-created_at').first()
    answered = _answered(interview)
    pages, excluded = [], []
    for title, keywords in REQUIRED:
        if title == 'Executive Summary':
            body, sources = _summary_body(deal, answered), 1
            reason = 'Required: every CIM opens with the deal summary (from the broker intake).'
        elif title == 'Financial Summary':
            body, sources = _financial_body(deal)
            reason = 'Required: every CIM states the financial results (from the financial review).'
        else:
            found = _matches(answered, keywords)
            sources = len(found)
            body = _bullets(found) or 'No Seller Interview answers on this topic yet. Add the content before approval.'
            reason = f'Required page; drafted from {sources} interview answer{"" if sources == 1 else "s"}.'
        pages.append({'title': title, 'body': body, 'kind': 'required', 'reason': reason, 'sources': sources})
    for kind, candidates in (('optional', OPTIONAL), ('industry', INDUSTRY.get(deal.industry, []))):
        for title, keywords in candidates:
            found = _matches(answered, keywords)
            label = 'Industry page' if kind == 'industry' else 'Optional page'
            if found:
                pages.append({'title': title, 'body': _bullets(found), 'kind': kind, 'sources': len(found),
                              'reason': f'{label}: included because {len(found)} interview answer'
                                        f'{" covers" if len(found) == 1 else "s cover"} this topic'
                                        + (f' for {deal.industry} businesses.' if kind == 'industry' else '.')})
            else:
                excluded.append({'title': title, 'kind': kind,
                                 'reason': f'{label}: left out because no interview answer covers this topic.'})
    return {'pages': pages, 'excluded': excluded}


def outline_text(deal, cim=None):
    """Slide outline as plain text: the latest CIM version's pages, or the composed draft when there is none."""
    lines = [f'{deal.company_name} ({deal.code}) — CIM slide outline', '']
    if cim is not None:
        lines.append(f'Version {cim.number} · {cim.status}')
        pages = [{'title': p.get('title', ''), 'body': p.get('body', ''), 'reason': ''} for p in cim.pages]
    else:
        lines.append('Draft composition (no CIM version saved yet)')
        pages = compose(deal)['pages']
    lines.append('')
    lines.append('Slide 1: Cover')
    for number, page in enumerate(pages, start=2):
        lines.append('')
        lines.append(f"Slide {number}: {page['title']}")
        if page.get('reason'):
            lines.append(f"  Why: {page['reason']}")
        for body_line in (page.get('body') or '').splitlines():
            lines.append(f'  {body_line}')
    return '\n'.join(lines) + '\n'
