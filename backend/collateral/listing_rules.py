"""Deterministic listing checks (LST-01..04, LST-06, LST-08): length, prose-only, titles, anonymity, required sections.

Each issue is (blocking, message). Saving a draft reports every issue; approval refuses while any
blocking issue remains. Warnings are advisory (for example a BBS title that does not follow the
website title).
"""
import re
from decimal import Decimal

from dealhack.services.quality import bbs_tier_code, validate_titles

MARKETPLACE_MAX = 4000
# The workflow's order (4-8), after the intro paragraph every approved Company Overview opens with (50 of 50).
# Business Model is optional: 1 of the 50 approved overviews has none.
OVERVIEW_SECTIONS = [
    ('intro', 'Intro', False),
    ('businessModel', 'Business Model', False),
    ('sbaFinancing', 'SBA Financing', False),  # "where applicable"
    ('digitalMarketing', 'Digital Marketing & Traffic', True),
    ('operations', 'Operations', True),
    ('growthOpportunities', 'Growth Opportunities', True),
    ('brokerTakeaways', 'Broker Takeaways', True),
    ('summary', 'Summary', True),
]
OVERVIEW_KEYS = [key for key, _, _ in OVERVIEW_SECTIONS]
# Traditional (not online-first) businesses (4-9): the marketing section is optional and named for what they have.
TRADITIONAL_TYPES = {'Wholesale', 'Services', 'Manufacturing', 'Other'}


def overview_sections(deal):
    """[(key, label, required)] of the Company Overview for this deal's business type."""
    if (deal.industry or '') not in TRADITIONAL_TYPES:
        return OVERVIEW_SECTIONS
    return [(key, 'Marketing & Customers', False) if key == 'digitalMarketing' else (key, label, required)
            for key, label, required in OVERVIEW_SECTIONS]

# Seen in the 50 approved Listing Info emails: subject noun + broker specialty line, per business type.
# The brand line comes from the organisation; organization.listing_rules['representation'][industry]
# = {"noun": ..., "specialty": ...} overrides an entry.
TECH_ECOM = 'Technology, Internet & eCommerce Business Brokers'
REPRESENTATION = {
    'E-commerce': ('Company', TECH_ECOM),
    'Amazon': ('Amazon FBA Company', 'Amazon eCommerce Business Brokers'),
    'SaaS': ('SaaS Company', 'SaaS Business Brokers'),
    'Agency': ('Agency', 'Agency Business Brokers'),
    'Wholesale': ('Company', TECH_ECOM),
    'Services': ('Company', 'Technology Business Brokers'),
    'Manufacturing': ('Company', TECH_ECOM),
    'Other': ('Company', TECH_ECOM),
}

BULLET_RE = re.compile(r'^\s*(?:[-*•▪●–>]|\d+[.)])\s+', re.M)
URL_RE = re.compile(r'https?://|\bwww\.|\b[\w-]+\.(?:com|net|org|io|co|ca|uk|shop|store|ai|app)\b|\S+@\S+\.\w+', re.I)
WORD_RE = re.compile(r"[a-z0-9][a-z0-9'&+-]*", re.I)
STOP = {'and', 'the', 'of', 'a', 'an', 'for', 'with', 'in', '&', 'since', 'to', 'by'}
# Words of a company name that describe a kind of business rather than this business; never flagged as fragments.
GENERIC = {'company', 'companies', 'group', 'holdings', 'supplies', 'supply', 'services', 'service', 'solutions', 'store',
           'stores', 'shop', 'online', 'digital', 'global', 'international', 'enterprises', 'industries', 'products',
           'brands', 'brand', 'agency', 'media', 'marketing', 'software', 'systems', 'technologies', 'technology',
           'partners', 'limited', 'corporation', 'incorporated', 'trading', 'goods', 'commerce', 'ecommerce', 'premium',
           'american', 'national', 'consulting', 'studio', 'studios', 'labs', 'designs', 'design', 'home', 'health'}


def representation(deal):
    rules = deal.organization.listing_rules or {}
    noun, specialty = REPRESENTATION.get(deal.industry, ('Company', TECH_ECOM))
    override = (rules.get('representation') or {}).get(deal.industry) or {}
    if isinstance(override, str):  # older brand settings stored only the specialty line
        override = {'specialty': override}
    noun, specialty = override.get('noun', noun), override.get('specialty', specialty)
    brand = rules.get('representation_brand') or deal.organization.name
    return {'heading': f'This {noun} is Represented by:', 'brand': brand, 'specialty': specialty,
            'line': f'This {noun} is Represented by: {brand} – {specialty}'[:200]}


def tier(deal):
    """Computed BBS tier. Open-price deals use verified earnings: adjusted SDE of the latest year in the
    approved financial review (in USD), never the unverified figure typed at intake."""
    from deals.financials import verified_sde_usd

    open_price = deal.price_type == 'open'
    earnings = verified_sde_usd(deal) if open_price else None
    code, reason = bbs_tier_code(deal.asking_price, earnings, open_price)
    if open_price and earnings is not None:
        reason += ' (verified SDE from the approved financial review)'
    elif open_price:
        reason = 'Open price, and there is no approved financial review to verify earnings; the administrator must confirm the tier'
    return code, reason


def derive_bbs_title(website_title, limit=70):
    """Shorten the website title to the BBS limit at a word (or ' | ' segment) boundary."""
    text = ' '.join(str(website_title or '').split())
    if len(text) <= limit:
        return text
    parts = text.split(' | ')
    kept = ''
    for part in parts:
        candidate = f'{kept} | {part}' if kept else part
        if len(candidate) > limit:
            break
        kept = candidate
    if kept:
        return kept
    cut = text[:limit + 1].rsplit(' ', 1)[0]
    return cut[:limit].rstrip(' ,;|-')


def _tokens(value):
    return [w.lower() for w in WORD_RE.findall(value or '') if w.lower() not in STOP]


def bbs_follows_website(website_title, bbs_title):
    """The BBS title should be a shortened form of the website title (abbreviations allowed: eCom, Pre-Qual)."""
    site, bbs = _tokens(website_title), _tokens(bbs_title)
    if not site or not bbs:
        return True
    matched = sum(1 for word in bbs if any(s == word or s.startswith(word) for s in site))
    return matched / len(bbs) >= 0.6


def identifiers(deal):
    """Strings that would identify the business; none may appear in listing copy."""
    found = []
    if deal.company_name and len(deal.company_name.strip()) >= 3:
        found.append(('company name', deal.company_name.strip()))
    if deal.website:
        domain = deal.website.lower()
        found.append(('website', domain))
        stem = domain.split('.')[0]
        if len(stem) >= 4 and stem not in {w.lower() for w in (deal.industry or '').split()}:
            found.append(('website name', stem))
    owner = (deal.owner_name or '').strip()
    if owner:
        found.append(('owner name', owner))  # surname alone is not checked: too many ordinary words collide
    for term in deal.anonymity_terms or []:
        term = str(term).strip()
        if len(term) >= 2:
            found.append(('distinctive term', term))
    return found


def fragments(deal):
    """Distinctive single words of the company name (e.g. "Zephyr" in "Zephyr Supplies LLC"): a warning, not a block,
    because a word like that can also be ordinary English."""
    industry = {w.lower() for w in WORD_RE.findall(deal.industry or '')}
    words = [w for w in WORD_RE.findall(deal.company_name or '') if len(w) >= 4]
    if len(words) < 2:
        return []  # a one-word name is already checked whole
    return [w for w in words if w.lower() not in GENERIC | STOP | industry | {'llc', 'inc', 'ltd', 'corp'}]


def brand_opener(deal):
    """organization.listing_rules['opener']: the phrase every marketplace description of the brand starts with."""
    return str(((deal.organization.listing_rules or {}) if deal.organization_id else {}).get('opener') or '').strip()


SBA_CLAIMS = ('allowed', 'confirmed', 'never')
SELLER_FINANCING_RE = re.compile(r'\bseller\b[^.\n]{0,40}\bfinanc|\bowner financ', re.I)


def brand_marketing(deal):
    """LST-09 (D66): organization.listing_rules['marketing']: sellerFinancingPhrase, sbaClaims (allowed | confirmed |
    never), bannedPhrases, closingLine. Empty for a brand that has not set them."""
    if not deal.organization_id:
        return {}
    return dict((deal.organization.listing_rules or {}).get('marketing') or {})


def _marketing_issues(deal, marketplace, overview, everything, parts):
    rules = brand_marketing(deal)
    if not rules:
        return []
    brand, issues = deal.organization.name, []
    for phrase in rules.get('bannedPhrases') or []:
        if phrase and re.search(r'(?<![\w])' + re.escape(phrase) + r'(?![\w])', everything, re.I):
            issues.append((True, f'{brand} listings never use "{phrase}"'))
    sba = rules.get('sbaClaims') or 'allowed'
    if sba == 'never' and SBA_RE.search(everything):
        issues.append((True, f'{brand} listings do not claim SBA financing; remove the SBA wording'))
    if (sba == 'confirmed' and 'marketplace' in parts and SBA_RE.search(marketplace)
            and not str(overview.get('sbaFinancing') or '').strip()):
        issues.append((True, f'{brand} claims SBA financing only when it is confirmed: fill in the Company Overview\'s '
                             'SBA Financing section, or remove the SBA wording'))
    if 'marketplace' in parts and marketplace.strip():
        closing = str(rules.get('closingLine') or '').strip()
        if closing and not _plain(marketplace).rstrip().endswith(_plain(closing)):
            issues.append((True, f'Marketplace description must end with the {brand} closing sentence: "{closing}"'))
        phrase = str(rules.get('sellerFinancingPhrase') or '').strip()
        if phrase and SELLER_FINANCING_RE.search(marketplace) and _plain(phrase) not in _plain(marketplace):
            issues.append((False, f'Warning: seller financing is mentioned; use the {brand} seller-financing phrase: '
                                  f'"{phrase}"'))
    return issues


def _leaks(deal, text):
    hits = []
    for label, value in identifiers(deal):
        if re.search(r'(?<![\w])' + re.escape(value) + r'(?![\w])', text, re.I):
            hits.append(f'{label} "{value}"')
    return hits


# A heading: a short line with no sentence ending, followed by more text (none in the 50 approved marketplace texts).
HEADING_RE = re.compile(r'^(?=.{2,60}$)(?!.*[.!?]["”’)]?$)[A-Z0-9][^\n]*$')
# Calibrated on the approved copy: ordinary words such as "problems" or "struggle" appear there, so only clear
# negatives are flagged; disclaimers and source references appear in none.
NEGATIVE_RE = re.compile(r'\b(lawsuits?|litigation|bankrupt\w*|insolven\w*|unprofitable|distress\w*|downturn|'
                         r'(?:revenue|sales|profits?|traffic|margins?) (?:has |have )?(?:declin\w*|dropp\w*|fell|fall\w*))\b',
                         re.I)
DISCLAIMER_RE = re.compile(r'(deemed reliable|not guaranteed|no guarantee|without warranty|for informational purposes|'
                           r'buyers? should verify|subject to verification|according to|\bsources?:|per the seller|'
                           r'seller claims|unverified)', re.I)
MARK_RE = re.compile(r"([\w&'-]+(?:\s[\w&'-]+){0,2})\s?[®™]")
SBA_RE = re.compile(r'\bSBA\b')
OVERVIEW_SIMILARITY_LIMIT = 0.4  # the approved copy's highest is 0.18
PARTS = ('marketplace', 'overview', 'titles')


def _plain(text):
    """For comparing the opener: trademark marks dropped, spaces collapsed, lower case."""
    return re.sub(r'\s+', ' ', str(text or '').replace('®', '').replace('™', '')).strip().lower()


def _marks(deal, text):
    """Names written with ® or ™ other than the brand's own (product names identify a business)."""
    brand = _plain(f'{deal.organization.name} {brand_opener(deal)}') if deal.organization_id else ''
    found = []
    for match in MARK_RE.finditer(text):
        word = match.group(1).split()[-1]
        if word.lower() not in brand:
            found.append(f'{word}{match.group(0)[-1]}')
    return list(dict.fromkeys(found))


def _marketplace_issues(deal, marketplace, overview):
    issues = []
    if not marketplace.strip():
        issues.append((True, 'Marketplace description is empty'))
    if len(marketplace) > MARKETPLACE_MAX:
        issues.append((True, f'Marketplace description is {len(marketplace):,} characters; the limit is {MARKETPLACE_MAX:,}'))
    if BULLET_RE.search(marketplace):
        issues.append((True, 'Marketplace description must be paragraphs only (bullet or numbered lines found)'))
    lines = [line.strip() for line in marketplace.split('\n') if line.strip()]
    headings = [line for line in lines[:-1] if HEADING_RE.match(line)]
    if headings:
        issues.append((True, 'Marketplace description must be paragraphs only, without headings: '
                             + ', '.join(f'"{h}"' for h in headings[:3])))
    if URL_RE.search(marketplace):
        issues.append((True, 'Marketplace description must not contain URLs, domains or email addresses'))
    leaks = _leaks(deal, marketplace)
    if leaks:
        issues.append((True, f'Marketplace description is not anonymous: contains {", ".join(leaks)}'))
    opener = brand_opener(deal)
    if opener and marketplace.strip() and not _plain(marketplace).startswith(_plain(opener)):
        issues.append((True, f'Marketplace description must start with the {deal.organization.name} opener: "{opener}"'))
    if SBA_RE.search(marketplace) and not str(overview.get('sbaFinancing') or '').strip():
        issues.append((False, 'Warning: the Marketplace description mentions SBA financing, but the Company Overview has '
                              'no SBA Financing section; confirm SBA financing applies'))
    marks = _marks(deal, marketplace)
    if marks:
        issues.append((False, f'Warning: a trademarked name appears ({", ".join(marks)}); product names can identify '
                              'the business'))
    negative = list(dict.fromkeys(m.group(1) for m in NEGATIVE_RE.finditer(marketplace)))
    if negative:
        issues.append((False, f'Warning: negative wording ({", ".join(negative)}); listings present the business '
                              'positively and leave such matters to due diligence'))
    disclaimers = list(dict.fromkeys(m.group(1) for m in DISCLAIMER_RE.finditer(marketplace)))
    if disclaimers:
        issues.append((False, f'Warning: disclaimer or source wording ({", ".join(disclaimers)}); listings do not '
                              'carry disclaimers or name their sources'))
    return issues


def _overview_issues(deal, overview, marketplace):
    issues = []
    for key, label, required in overview_sections(deal):
        if required and not str(overview.get(key) or '').strip():
            issues.append((True, f'Company Overview section "{label}" is empty'))
    text = '\n'.join(str(overview.get(k) or '') for k in OVERVIEW_KEYS)
    leaks = _leaks(deal, text)
    if leaks:
        issues.append((True, f'Company Overview is not anonymous: contains {", ".join(leaks)}'))
    alike = similarity(marketplace, text) if marketplace.strip() and text.strip() else 0
    if alike >= OVERVIEW_SIMILARITY_LIMIT:
        issues.append((True, f'Company Overview repeats the Marketplace description ({round(alike * 100)}% similar; '
                             f'it must be written differently, below {round(OVERVIEW_SIMILARITY_LIMIT * 100)}%)'))
    if URL_RE.search(text):
        issues.append((False, 'Warning: the Company Overview contains a web address; make sure it does not identify '
                              'the business'))
    return issues


def _title_issues(deal, titles):
    issues = []
    for message in validate_titles(titles['websiteTitle'], titles['bbsTitle'], titles['bbsSubtitle']):
        issues.append((True, message[0].upper() + message[1:]))
    for key, label in (('websiteTitle', 'Website title'), ('bbsTitle', 'BBS title'), ('bbsSubtitle', 'BBS subtitle')):
        if not titles[key].strip():
            issues.append((True, f'{label} is empty'))
    if not bbs_follows_website(titles['websiteTitle'], titles['bbsTitle']):
        issues.append((False, 'Warning: the BBS title should be a shortened form of the website title'))
    leaks = _leaks(deal, '\n'.join(titles.values()))
    if leaks:
        issues.append((True, f'Titles are not anonymous: contains {", ".join(leaks)}'))
    return issues


def check(deal, data, parts=PARTS):
    """[(blocking, message)] for a listing payload; `parts` limits the checks to some of marketplace, overview and
    titles (the AI writer checks each reply on its own)."""
    marketplace = data.get('marketplace') or ''
    overview = data.get('overview') or {}
    titles = {'websiteTitle': data.get('websiteTitle') or '', 'bbsTitle': data.get('bbsTitle') or '',
              'bbsSubtitle': data.get('bbsSubtitle') or ''}
    issues = []
    texts = []
    if 'marketplace' in parts:
        issues += _marketplace_issues(deal, marketplace, overview)
        texts.append(marketplace)
    if 'overview' in parts:
        issues += _overview_issues(deal, overview, marketplace)
        texts.append('\n'.join(str(overview.get(k) or '') for k in OVERVIEW_KEYS))
    if 'titles' in parts:
        issues += _title_issues(deal, titles)
        texts.append('\n'.join(titles.values()))
    everything = '\n'.join(texts)
    issues += _marketing_issues(deal, marketplace, overview, everything, parts)
    if any(blocking and 'SBA' in message for blocking, message in issues):  # the brand rule already says it
        issues = [(b, m) for b, m in issues if b or 'mentions SBA financing' not in m]
    found = [w for w in fragments(deal) if re.search(r'(?<![\w])' + re.escape(w) + r'(?![\w])', everything, re.I)]
    if found:
        issues.append((False, f'Warning: part of the company name appears ({", ".join(found)}); make sure it does not identify the business'))
    return issues


# ---- relaunch: similarity, figures and the editorial comparison (prototype G1.6.2) ------------------------

SIMILARITY_LIMIT = 0.6
FIGURE_RE = re.compile(r'\$\s?\d[\d,]*(?:\.\d+)?\s?[MKB]?|\b\d+(?:\.\d+)?%')
NORM_RE = re.compile(r'[^a-z0-9$%]+')
SENTENCE_RE = re.compile(r'(?<=[.!?])\s+')


def _norm(text):
    return NORM_RE.sub(' ', str(text or '').lower()).strip()


def similarity(a, b):
    """Word-trigram Jaccard similarity, rounded to 3 places (0 when either text has fewer than 3 words)."""
    def grams(text):
        words = _norm(text).split()
        return {' '.join(words[i:i + 3]) for i in range(len(words) - 2)}
    first, second = grams(a), grams(b)
    if not first or not second:
        return 0.0
    shared = len(first & second)
    return round(shared / (len(first) + len(second) - shared), 3)


def figure_tokens(text):
    """Dollar amounts and percentages, normalized the way the prototype does ("$3.4M", "59%")."""
    return [m.group(0).replace(' ', '').replace(',', '') for m in FIGURE_RE.finditer(str(text or ''))]


def _money_forms(value):
    """The ways copy usually writes an amount: $714000, $714K, $0.7M, $0.71M, $1.25M, $1.3M ..."""
    value = abs(Decimal(value))
    forms = {f'${value:.0f}'}
    for divisor, unit in ((Decimal(1000), 'K'), (Decimal(1000000), 'M'), (Decimal(1000000000), 'B')):
        scaled = value / divisor
        if scaled < Decimal('0.1'):
            continue
        for places in (0, 1, 2):
            text = f'{scaled:.{places}f}'
            if '.' in text:
                text = text.rstrip('0').rstrip('.')
            forms.add(f'${text}{unit}')
    return forms


def _percent_forms(ratio):
    pct = Decimal(ratio) * 100
    return {f'{pct:.0f}%', f'{pct:.1f}%'.replace('.0%', '%')}


def fact_figures(deal):
    """Figures the listing may quote: approved financials (amounts, margins, growth), add-backs, and every
    figure written in the Seller Interview answers, the approved CIM pages and the deal description."""
    from deals import financials

    tokens = set()
    review = financials.current_review(deal)
    rows = financials.review_rows(review) if review else []
    for row in rows:
        for key in financials.METRICS:
            if row.get(key) is not None:
                tokens |= _money_forms(Decimal(str(row[key])))
        revenue = row.get('revenue')
        for key in ('grossProfit', 'sde', 'ebitda', 'netIncome'):
            if revenue and row.get(key) is not None:
                tokens |= _percent_forms(Decimal(str(row[key])) / Decimal(str(revenue)))
    by_year = sorted((r for r in rows if r.get('revenue')), key=lambda r: financials.period_key(r['year']))
    for prev, cur in zip(by_year, by_year[1:]):
        for key in ('revenue', 'sde', 'ebitda'):
            if prev.get(key) and cur.get(key) is not None:
                tokens |= _percent_forms((Decimal(str(cur[key])) - Decimal(str(prev[key]))) / abs(Decimal(str(prev[key]))))
    for item in financials.review_addbacks(review) if review else []:
        tokens |= _money_forms(Decimal(str(item['amount'])))
    if deal.asking_price:
        tokens |= _money_forms(deal.asking_price)
    texts = [deal.description or '']
    interview = deal.interviews.order_by('-created_at').first()
    if interview:
        texts += [q.answer or '' for q in interview.questions.all()]
    cim = deal.cim_versions.filter(status='approved').first()
    if cim:
        texts += [f"{p.get('title', '')}\n{p.get('body', '')}" for p in cim.pages or [] if isinstance(p, dict)]
    for text in texts:
        tokens |= set(figure_tokens(text))
    return tokens


def _overview_text(values):
    overview = (values or {}).get('overview') or {}
    return '\n'.join(str(overview.get(k) or '') for k in OVERVIEW_KEYS)


def _first(text):
    return SENTENCE_RE.split(str(text or '').strip())[0] if str(text or '').strip() else ''


def _leads(text):
    return [_first(p)[:70] for p in re.split(r'\n\s*\n+', str(text or '')) if p.strip()]


def unsupported_figures(values, facts):
    used = dict.fromkeys(figure_tokens(f"{values.get('marketplace') or ''}\n{_overview_text(values)}"))
    return [token for token in used if token not in facts]


def relaunch_issues(values, previous, facts):
    """[(blocking, message)]: copy must be re-worded against the prior launch; unknown figures are a warning."""
    issues = []
    if previous is not None:
        sim_m = similarity(previous.get('marketplace'), values.get('marketplace'))
        if sim_m >= SIMILARITY_LIMIT:
            issues.append((True, f'Relaunch Marketplace description is {round(sim_m * 100)}% similar to the prior launch '
                                 f'(must be below {round(SIMILARITY_LIMIT * 100)}%)'))
        sim_o = similarity(_overview_text(previous), _overview_text(values))
        if sim_o >= SIMILARITY_LIMIT:
            issues.append((True, f'Relaunch Company Overview is {round(sim_o * 100)}% similar to the prior launch '
                                 f'(must be below {round(SIMILARITY_LIMIT * 100)}%)'))
    if facts is not None:
        extra = unsupported_figures(values, facts)
        if extra:
            issues.append((False, 'Warning: figures not found in the verified sources, confirm before approval: ' + ', '.join(extra)))
    return issues


def editorial_compare(previous, current, facts):
    """Rows comparing the prior launch's listing with the current draft (prototype editorialCompare)."""
    previous, current = previous or {}, current or {}
    prev_m, cur_m = previous.get('marketplace') or '', current.get('marketplace') or ''
    before = list(dict.fromkeys(figure_tokens(f'{prev_m}\n{_overview_text(previous)}')))
    after = list(dict.fromkeys(figure_tokens(f'{cur_m}\n{_overview_text(current)}')))
    unsupported = [t for t in after if t not in facts]
    sim_m = similarity(prev_m, cur_m)
    sim_o = similarity(_overview_text(previous), _overview_text(current))
    rows = [
        {'item': 'Opening sentence', 'before': _first(prev_m), 'after': _first(cur_m), 'ok': _first(prev_m) != _first(cur_m)},
        {'item': 'Paragraph leads', 'before': ' / '.join(_leads(prev_m)[1:4]), 'after': ' / '.join(_leads(cur_m)[1:4]),
         'ok': _leads(prev_m)[1:] != _leads(cur_m)[1:]},
        {'item': 'Marketplace similarity', 'before': '', 'after': f'{round(sim_m * 100)}%', 'ok': sim_m < SIMILARITY_LIMIT},
        {'item': 'Company Overview similarity', 'before': '', 'after': f'{round(sim_o * 100)}%', 'ok': sim_o < SIMILARITY_LIMIT},
        {'item': 'Figures used', 'before': ', '.join(before) or 'none', 'after': ', '.join(after) or 'none', 'ok': not unsupported},
    ]
    return {'rows': rows, 'marketplaceSimilarity': sim_m, 'overviewSimilarity': sim_o, 'unsupported': unsupported,
            'ok': all(r['ok'] for r in rows)}


def messages(issues):
    return [message for _, message in issues]


def blocking(issues):
    return [message for is_blocking, message in issues if is_blocking]
