"""Automatic research when a deal is created (RES-01..03, INT-01/02). The client's SOW: "Creation of a new deal
triggers preliminary research and prepopulated interview immediately".

1. The company website is read (deals.website: public pages only, robots.txt respected).
2. One AI call (research_website) takes facts from those pages, each with the exact words of the page it comes from,
   and names two or three neutral industry topics.
3. One AI call with OpenAI's web search (research_industry) researches the industry and market for those topics.
   The server then reads the pages its findings cite (deals.website.read_page). The search is never sent the company's name or website, the seller, the deal's notes or the fact that the business is for sale.
4. Code keeps a finding only when its quote is found on the page it cites and every number in it is in the quote.
5. Findings are saved as unverified ResearchItems (added_by None: AI research) for the broker to verify in Research &
   context. Buyer-facing documents never cite them (RES-02).
Each part runs once per deal (recorded in Deal.auto_research): later runs (Regenerate, Try again) reuse what was
found. A part runs again only when it could not finish (the website could not be read, the AI was unavailable) or
its input changed (a new website or industry).
"""
import json
import re
import unicodedata
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from operations.ai import AiBlocked, ai_complete, clean_url, extract_json, integration_status

from .models import ResearchItem
from .research import TOPICS
from .website import SiteError, read_page, read_site, same_site

LABELS = dict(TOPICS)
WEBSITE_TOPICS = ('website', 'products', 'model', 'customers', 'growth', 'rationale')
INDUSTRY_TOPICS = ('industry', 'market', 'customers', 'growth', 'rationale')
COMPANY_TOPICS = ('website', 'products', 'model', 'customers')  # facts about the company itself
MAX_WEBSITE, MAX_INDUSTRY, MAX_PER_TOPIC = 16, 8, 4
MAX_CITED_PAGES = 12  # pages read to check the industry findings' quotes
NUMBER_RE = re.compile(r'\d[\d,]*(?:\.\d+)?')
EMPHASIS_RE = re.compile(r'\*{2,}|_{2,}')  # markdown bold in opened pages and in replies
WEBSITE_SYSTEM = (
    "You research a company from the pages of its own website for an M&A broker. Rules:\n"
    "- Take facts only from the PAGES. Each finding states one fact about the company in one sentence, with the "
    "exact words of the page that show it (\"quote\": copied character for character, at most 300 characters) and "
    "that page's \"url\".\n"
    "- Copy every number exactly as the quote writes it. No estimates and no conclusions the page does not state.\n"
    "- topic is one of: website (who the company is: history, location, team, size), products (products and "
    "services), model (how it makes and sells: channels, pricing, subscriptions, suppliers, fulfilment), customers "
    "(who buys), growth (plans or opportunities the page states), rationale (a strength a buyer would value).\n"
    f"- At most {MAX_PER_TOPIC} findings per topic and {MAX_WEBSITE} in all, the most useful first.\n"
    "- \"topics\": two or three short, general terms for the industry or product market of this kind of business, "
    "to research it on the web (for example \"natural dog treats\"). Never a company or brand name, a person, a "
    "place or a number.\n"
    'Return ONLY JSON: {"findings": [{"topic": "products", "statement": "...", "quote": "...", "url": "..."}], '
    '"topics": ["..."]}'
)
INDUSTRY_SYSTEM = (
    "You research an industry for an M&A broker. Use web search to find recent, reliable information on the "
    "TOPICS: market size and growth, trends, customer demand, competition, regulation, and what buyers of such "
    "businesses value. Prefer industry reports, trade press and official statistics. Do not look up any specific "
    "company. Open the pages you use.\n"
    'Then reply with JSON only: {"findings": [{"topic": "market", "statement": "one sentence", "quote": "the exact '
    'words of the opened page that show it", "url": "that page\'s address"}]}. topic is one of: industry '
    "(structure, trends, regulation), market (size, growth, competition), customers (demand and buying behaviour), "
    "growth (opportunities in the market), rationale (why buyers invest in such businesses). Copy numbers exactly "
    f"as the quote writes them. Four to {MAX_INDUSTRY} findings."
)


def enabled():
    """Research runs only with a real AI provider (never on the development stand-in) and AI_RESEARCH on."""
    return settings.AI_RESEARCH and integration_status()['configured']


# ---- checks -------------------------------------------------------------------------------------

def plain(text):
    """Lower-case text with typographic quotes and dashes made plain, browser line labels ("L12: ") and citation
    marks removed and all whitespace single spaces: for finding a quote on a page."""
    text = unicodedata.normalize('NFKC', str(text or ''))
    text = re.sub(r'(?m)^\s*L\d+:\s?', '', text)
    text = EMPHASIS_RE.sub('', re.sub(r'【[^】]*】', ' ', text))
    text = re.sub(r'[‘’‚′`´]', "'", text)
    text = re.sub(r'[“”„″]', '"', text)
    text = re.sub(r'[‐-―−]', '-', text)
    return ' '.join(text.lower().split())


def quote_on_page(quote, page_text):
    """Every part of the quote (split at ellipses) is on the page, and together they say something (20+ letters)."""
    parts = [part.strip(' .,;:-"\'') for part in re.split(r'\.\.\.|…', plain(quote))]
    parts = [part for part in parts if len(part) >= 12]
    if sum(len(part) for part in parts) < 20:
        return False
    page = plain(page_text)
    return all(part in page for part in parts)


def numbers(text):
    return {n.replace(',', '') for n in NUMBER_RE.findall(text or '')}


def address(url):
    """A URL without its fragment and trailing slash, host in lower case: for matching a cited page."""
    parts = urlsplit(str(url or '').strip())
    return f'{(parts.hostname or "").removeprefix("www.")}{parts.path.rstrip("/")}{"?" + parts.query if parts.query else ""}'


def kept_findings(rows, pages, topics, limit, existing):
    """[(topic, statement, quote, url)] that pass every check; at most MAX_PER_TOPIC per topic and `limit` in all."""
    by_address = {address(page['url']): page for page in pages}
    kept, counts, seen = [], {}, set(existing)
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        topic = str(row.get('topic') or '').strip().lower()
        statement = ' '.join(EMPHASIS_RE.sub('', re.sub(r'【[^】]*】', ' ', str(row.get('statement') or ''))).split())
        quote = ' '.join(EMPHASIS_RE.sub('', str(row.get('quote') or '')).split())
        page = by_address.get(address(row.get('url')))
        if topic not in topics or page is None or not 20 <= len(statement) <= 400 or len(quote) > 600:
            continue
        if not quote_on_page(quote, page['text']) or not numbers(statement) <= numbers(quote):
            continue
        key = plain(statement)
        if key in seen or counts.get(topic, 0) >= MAX_PER_TOPIC:
            continue
        seen.add(key)
        counts[topic] = counts.get(topic, 0) + 1
        kept.append((topic, statement, quote, page['url']))
        if len(kept) >= limit:
            break
    return kept


def neutral_topics(topics, deal):
    """Up to three topics that name no company, brand, person or number: the only words the web search is given."""
    host = site_host(deal)
    banned = [plain(deal.company_name), plain(re.sub(r'\b(co|inc|llc|ltd|corp|company)\b\.?', '', deal.company_name, flags=re.I))]
    if host:
        banned.append(host.removeprefix('www.').split('.')[0])
    banned += [word for word in plain(deal.owner_name).split() if len(word) >= 3]
    kept = []
    for topic in topics if isinstance(topics, list) else []:
        text = ' '.join(str(topic).split())
        low = plain(text)
        if not 3 <= len(text) <= 60 or re.search(r'\d', text) or low in [plain(t) for t in kept]:
            continue
        if any(name and re.search(rf'\b{re.escape(name)}\b', low) for name in banned):
            continue
        kept.append(text)
    return kept[:3]


# ---- the two research calls ---------------------------------------------------------------------

def research_website(deal, job, pages):
    """(findings, topics) from the company's own pages. With no pages, only the topics are asked for."""
    description = ' '.join((deal.description or '').split())[:1500]
    prompt = f'COMPANY: {deal.company_name}\nINDUSTRY: {deal.industry}\nDESCRIPTION (for the topics only): {description}'
    if pages:
        prompt += '\n\nPAGES:\n' + '\n\n'.join(f'[page {i}] {page["url"]}\n{page["title"]}\n{page["text"]}'
                                               for i, page in enumerate(pages, start=1))
    else:
        prompt += '\n\nThe website could not be read: return no findings, only the topics.'

    def validate(text):
        try:
            data = extract_json(text)
        except ValueError as exc:
            return str(exc) or 'not valid JSON'
        if not isinstance(data, dict) or not isinstance(data.get('findings', []), list):
            return 'expected {"findings": [...], "topics": [...]}'
        return None

    data = extract_json(ai_complete('research_website', prompt, system=WEBSITE_SYSTEM, deal=deal, job=job,
                                    agent='research', confidential=True, validate=validate))
    return data.get('findings') or [], data.get('topics') or []


def research_industry(deal, job, topics):
    """(findings, pages) from a web search on the industry topics; the prompt holds no deal data."""
    prompt = f'INDUSTRY: {deal.industry}\nTOPICS: {"; ".join(topics)}'
    # Never from the cache: an earlier search's findings would be saved with today's retrieval date.
    envelope = json.loads(ai_complete('research_industry', prompt, system=INDUSTRY_SYSTEM, deal=deal, job=job,
                                      agent='research', confidential=False, use_cache=False))
    try:
        data = extract_json(envelope.get('reply') or '')
    except ValueError:
        data = {}
    findings = data.get('findings') if isinstance(data, dict) else data
    findings = findings if isinstance(findings, list) else []
    return findings, read_cited(findings, envelope.get('pages') or [])


def read_cited(findings, pages):
    """The pages to check the findings' quotes against: the search reports only addresses, so each page a finding
    cites is read here (once, at most MAX_CITED_PAGES). A finding's address loses its tracking parameters. A page that
    cannot be read is left out, and so are the findings that cite it."""
    pages = [dict(page) for page in pages if isinstance(page, dict)]
    have = {address(page.get('url')) for page in pages if page.get('text')}
    tried = set()
    for row in findings:
        if not isinstance(row, dict):
            continue
        url = clean_url(row.get('url'))
        row['url'] = url
        key = address(url)
        if not url or key in have or key in tried or len(tried) >= MAX_CITED_PAGES:
            continue
        tried.add(key)
        try:
            page = read_page(url)
        except SiteError:
            continue
        pages.append({'url': url, 'text': page['text']})
        have.add(key)
    return [page for page in pages if page.get('text')]


# ---- the research step --------------------------------------------------------------------------

def save(deal, findings):
    now = timezone.now()
    for topic, statement, quote, url in findings:
        ResearchItem.objects.create(deal=deal, topic=topic, statement=statement[:1000], quote=quote[:1000],
                                    source_url=url[:1000], retrieved_at=now, confidence='medium', added_by=None)
    return len(findings)


def facts(count):
    return f"{count} fact{'s' if count != 1 else ''}"


def run(deal, job):
    """Research the deal: {'website': facts saved, 'industry': facts saved, 'message': for the broker, '' when there
    was nothing left to do}. Never raises for research problems (research is advisory): they are explained in the
    message."""
    record = dict(deal.auto_research or {})
    site_done = bool(deal.website) and (record.get('website') or {}).get('site') == deal.website
    industry_done = (record.get('industry') or {}).get('industry') == deal.industry
    result, notes, ran = {'website': 0, 'industry': 0}, [], []
    if (site_done or not deal.website) and industry_done:
        return {**result, 'message': ''}

    def remember(part, value):
        record[part] = value
        type(deal).objects.filter(id=deal.id).update(auto_research=record)
        deal.auto_research = record

    existing = {plain(item.statement) for item in deal.research_items.all()}
    topics = []
    if not site_done:
        pages, error = [], 'No website was entered'
        if deal.website:
            site = read_site(deal.website)
            pages, error = site['pages'], site['error']
        if pages or not industry_done:  # with no pages, the call only names topics for the industry search
            try:
                rows, topics = research_website(deal, job, pages)
                found = kept_findings(rows, pages, WEBSITE_TOPICS, MAX_WEBSITE, existing)
                existing |= {plain(statement) for _, statement, _, _ in found}
                result['website'] = save(deal, found)
                topics = neutral_topics(topics, deal)
                if topics:
                    remember('topics', topics)
                if pages:
                    ran.append('website')
                    remember('website', {'site': deal.website, 'at': timezone.now().isoformat(),
                                         'found': result['website']})
            except AiBlocked as exc:
                notes.append(f'The website facts were not researched: {exc}')
        if error:
            notes.append(f'The company website could not be read: {error.rstrip(".")}.' if deal.website
                         else 'No website was entered, so only the industry was researched.')
    if not industry_done:
        topics = topics or neutral_topics(record.get('topics'), deal) or [deal.industry]
        try:
            rows, pages = research_industry(deal, job, topics)
            result['industry'] = save(deal, kept_findings(rows, pages, INDUSTRY_TOPICS, MAX_INDUSTRY, existing))
            ran.append('industry')
            remember('industry', {'industry': deal.industry, 'topics': topics, 'at': timezone.now().isoformat(),
                                  'found': result['industry']})
        except AiBlocked as exc:
            notes.append(f'The industry was not researched: {exc}')
    parts = [f"{facts(result['website'])} on the company website"] if 'website' in ran else []
    if 'industry' in ran:
        parts.append(f"{result['industry'] if parts else facts(result['industry'])} on the industry and market")
    found = [f"Research found {' and '.join(parts)}; check them in Research & context."] if parts else []
    return {**result, 'message': ' '.join(found + notes)}


def site_host(deal):
    website = deal.website or ''
    return urlsplit(website if '//' in website else f'https://{website}').hostname if website else None


def company_facts(deal, limit=2500):
    """The facts found on the company's own website, for drafting interview answers: one line each, with the words
    of its source. Industry findings never count: they describe the market, not this company."""
    host = site_host(deal)
    lines = [f'- {item.statement}' + (f' (source text: "{item.quote}")' if item.quote else '')
             for item in deal.research_items.filter(topic__in=COMPANY_TOPICS).order_by('created_at')
             if host and same_site(urlsplit(item.source_url or '').hostname, host)]
    text = '\n'.join(lines)
    return text if len(text) <= limit else text[:limit].rsplit('\n', 1)[0]


def all_facts(deal, limit=3000):
    """Every research fact, labelled by topic, for writing company- and industry-specific questions."""
    lines = [f'- {LABELS.get(item.topic, item.topic)}: {item.statement}'
             for item in deal.research_items.order_by('topic', 'created_at')]
    text = '\n'.join(lines)
    return text if len(text) <= limit else text[:limit].rsplit('\n', 1)[0]
