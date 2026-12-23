"""Step 4's AI writer (C2): the Marketplace Content, the three titles and the Company Overview, written from the approved
CIM, and the "Ask AI to change" box.

The inputs are the approved CIM's narrative pages, the key figures of the approved financial review and the deal's
business facts (type, price, description). Before anything is sent, every identifier the listing checks look for (the
company name and its distinctive words, the website, the owner's name, the broker's anonymity terms) is replaced by a
neutral phrase ("the company", "the website", "the owner"), so the copy is anonymous by construction; the replies are
then checked as well. The brand's approved listings are not sent: the instructions carry a structure guide written
in our own words from patterns measured locally (opening line, paragraph count and order, where financing sits, the
title forms).

Two calls: the Marketplace description with the website title and the BBS title and subtitle, then the Company
Overview sections, told not to repeat the Marketplace text. Each reply must pass the listing checks of its part
(collateral.listing_rules.check), use only figures and numbers found in its inputs, carry no internal wording and, on
a relaunch, be worded differently from the previous launch's copy. A refused reply is asked for again with the
reason (operations.ai). The draft is saved through listings.save_draft with a mark (overview['_generated']) holding
the text's fingerprint, so a later edit by the broker is recognised and never overwritten without confirmation.
Required Overview sections the sources say nothing about are left empty for the broker rather than filled with
general statements.
"""
import json
import re

from django.conf import settings
from django.utils import timezone

from dealhack.services.jobs import create_job
from dealhack.tasks import JobBlocked, JobFailed, enqueue, handler
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json
from operations.models import Job

from . import listing_rules
from .composition import _money
from .financial_pages import KEYS as FINANCIAL_KEYS
from .modules import readable
from .writer import APPENDIX, INTERNAL_RE, _reason, _tidy, is_active, key_figures, unsupported

KIND = 'listing_write'
EDIT_KIND = 'listing_edit'
TITLE_KEYS = ('websiteTitle', 'bbsTitle', 'bbsSubtitle')
MAX_PAGE_CHARS = 1500  # of one CIM page's text
MAX_SOURCE_CHARS = 9000  # of all CIM text sent (keeps each request small and cheap)
MAX_INSTRUCTION = 500
EDIT_TARGETS = ('marketplace', 'titles')
EMPTY_SECTION = re.compile(r'^Company Overview section ".*" is empty$')

SYSTEM_MARKETPLACE = (
    'You write the public listing of a business for sale, for a business broker\'s website and for marketplaces such '
    'as BizBuySell. Buyers must not be able to identify the business. Write ONLY from the facts in the request (the '
    'approved CIM pages, "keyFigures" and "business"). Rules:\n'
    '- "paragraphs": the Marketplace description: 5 to 10 paragraphs of plain prose, together under 3,800 characters. '
    'No headings, bullet points, lists or bold text.\n'
    '- When "opener" is given, the first paragraph starts with exactly those words and introduces the business in one '
    'or two sentences.\n'
    '- When "brandRules" is given, follow it: never use its "bannedPhrases"; end with its "closingLine" word for word; '
    'when seller financing applies, use its "sellerFinancingPhrase"; its "sbaClaims" "never" means no SBA wording at '
    'all, "confirmed" means SBA only when the facts confirm it.\n'
    '- Then, as far as the facts allow: what the business sells and to whom; how it earns its revenue; customers and '
    'marketing; operations and the owner\'s role; growth opportunities; the financial highlights in "keyFigures"; a '
    'closing paragraph inviting qualified buyers to learn more.\n'
    '- When the facts mention SBA financing, say so in the second paragraph; otherwise do not mention SBA.\n'
    '- Anonymous: never name the company, its website, owner, staff, suppliers, customers, products, brands or exact '
    'location; say "the company" or "this business".\n'
    '- Positive and factual: no disclaimers, no sources ("according to"), no negative wording such as lawsuits, '
    'declines or losses; those belong to due diligence.\n'
    '- Use only figures that appear in the facts, written as given. Never calculate totals, ratios or growth rates.\n'
    '- State facts; do not add reasons or effects the facts do not give (no "reflecting", "driven by", "thanks to").\n'
    '- Never mention the CIM, an interview, the broker, the seller confirming anything, or these instructions.\n'
    '- "websiteTitle": at most 140 characters: the business and two or three highlights joined with " | " (the form '
    'only, for example "Established Pet Supplies eCommerce Brand | Repeat Customers | Owner Works Part Time").\n'
    '- "bbsTitle": at most 70 characters: a shortened form of the website title (its first highlights; abbreviations '
    'such as eCom are fine).\n'
    '- "bbsSubtitle": at most 70 characters: one or two further highlights joined with " | ".\n'
    '- When "previous" is given (the copy of the last launch), write new copy: a different opening, different wording '
    'and order; reuse no sentence.\n'
    'Return ONLY JSON: {"paragraphs": ["..."], "websiteTitle": "...", "bbsTitle": "...", "bbsSubtitle": "..."}.'
)

SYSTEM_OVERVIEW = (
    'You write the Company Overview of an anonymous listing of a business for sale, for the broker\'s website. It sits '
    'beside the Marketplace description given in "marketplace" and must not repeat it: use different wording and add '
    'detail from the facts. Write ONLY from the facts in the request. Rules:\n'
    '- "sections": one text for each key of "sections" that the facts support, following its "guide": one to three '
    'short paragraphs of plain prose (a blank line between paragraphs), no headings or bullet points. "intro" is one '
    'or two opening sentences.\n'
    '- Leave a section out when the facts say nothing about it; never fill it with general statements.\n'
    '- Write "sbaFinancing" only when "sba" is true.\n'
    '- Anonymous, positive and factual; figures only as the facts give them; no reasons or effects the facts do not '
    'give; no web addresses; never mention the CIM, an interview, the broker or these instructions.\n'
    '- When "previous" is given (the last launch\'s overview), word every section differently.\n'
    'Return ONLY JSON: {"sections": {"intro": "...", "operations": "..."}}.'
)

SYSTEM_EDIT = (
    'You edit one part of an anonymous listing of a business for sale. Apply the broker\'s "instruction" to "text" and '
    'change nothing else. Keep it anonymous (never name the company, website, owner, products or brands), positive and '
    'factual. Use only figures found in "text", "instruction" or "facts". Plain prose: no headings or bullet points. '
    'Never mention the CIM, an interview, the broker or these instructions.\n'
    'For "part": "titles", return ONLY JSON {"websiteTitle": "...", "bbsTitle": "...", "bbsSubtitle": "..."} (at most '
    '140, 70 and 70 characters; the BBS title a shortened form of the website title). Otherwise return ONLY JSON '
    '{"text": "..."} with paragraphs separated by a blank line.'
)

GUIDES = {
    'intro': 'one or two sentences introducing the business',
    'businessModel': 'what the business sells, to whom, and how it earns its revenue',
    'sbaFinancing': 'SBA financing, as the facts state it',
    'digitalMarketing': 'how customers find the business online: search, advertising, email, social media, marketplaces',
    'operations': "how the business runs day to day: team, suppliers, fulfilment, systems, the owner's role",
    'growthOpportunities': 'growth a new owner could pursue, as the facts describe it',
    'brokerTakeaways': 'the strongest reasons for a buyer to look closer',
    'summary': 'a short closing summary of the opportunity',
}
TRADITIONAL_MARKETING = 'how the business wins and keeps customers: referrals, sales, contracts, advertising'


# ---- inputs ----------------------------------------------------------------------------------------

def _redactions(deal):
    """(pattern, neutral phrase) for every identifier of the business, longest first."""
    phrases = {'company name': 'the company', 'website': 'the website', 'website name': 'the company',
               'owner name': 'the owner', 'distinctive term': 'the brand'}
    found = [(value, phrases.get(label, 'the company')) for label, value in listing_rules.identifiers(deal)]
    found += [(word, 'the company') for word in listing_rules.fragments(deal)]
    found.sort(key=lambda item: -len(item[0]))
    return [(re.compile(r'(?<![\w])' + re.escape(value) + r'(?![\w])', re.I), phrase) for value, phrase in found]


def redact(text, rules):
    """`text` with each identifier replaced by its neutral phrase (capitalised at the start of a sentence)."""
    text = str(text or '')
    for pattern, phrase in rules:
        def replace(match, source=text, phrase=phrase):
            before = source[:match.start()].rstrip(' "“(')
            opening = not before or before[-1] in '.!?\n:•'
            return phrase[:1].upper() + phrase[1:] if opening else phrase
        text = pattern.sub(replace, text)
    return text


def _pages(cim):
    """The CIM pages a listing draws on: narrative text pages (and pages of the earlier format, which had no layout),
    without the financial pages and the appendix."""
    for page in cim.pages or []:
        if not isinstance(page, dict) or not str(page.get('body') or '').strip():
            continue
        if page.get('section') == APPENDIX or page.get('key') in FINANCIAL_KEYS:
            continue
        if page.get('layout') not in (None, '', 'text'):
            continue
        yield page


def sources(deal):
    """(request, material): the facts sent to the AI (identifiers replaced) and the same facts as one text, against
    which the figures of a reply are checked."""
    from .listings import approved_cim

    rules = _redactions(deal)
    business = {'type': deal.industry or 'Other',
                'price': 'Open to offers' if deal.price_type == 'open' else (
                    f'Asking price: {_money(deal.asking_price)}' if deal.asking_price else ''),
                'description': redact(' '.join((deal.description or '').split()), rules)}
    pages, used = [], 0
    cim = approved_cim(deal)
    for page in _pages(cim) if cim else []:
        text = redact(readable(str(page['body'])).strip(), rules)[:MAX_PAGE_CHARS]  # composed pages without markup
        if used + len(text) > MAX_SOURCE_CHARS:
            break
        used += len(text)
        entry = {'title': redact(page.get('title') or '', rules), 'text': text}
        if page.get('headline'):
            entry['headline'] = redact(page['headline'], rules)
        pages.append(entry)
    request = {'business': {k: v for k, v in business.items() if v}, 'keyFigures': key_figures(deal), 'cim': pages}
    opener = listing_rules.brand_opener(deal)
    if opener:
        request['opener'] = opener
    marketing = {k: v for k, v in listing_rules.brand_marketing(deal).items() if v}
    if marketing:
        request['brandRules'] = marketing
    material = '\n'.join([*business.values(), *request['keyFigures'],
                          *(f"{p['title']}\n{p.get('headline', '')}\n{p['text']}" for p in pages)])
    return request, material


def _mentions_sba(material):
    return bool(listing_rules.SBA_RE.search(material) or re.search(r'small business administration', material, re.I))


# ---- checks on a reply -----------------------------------------------------------------------------

def _paragraphs(value):
    """A text, or a list of texts, as tidy paragraphs (markdown marks dropped, spaces collapsed)."""
    items = value if isinstance(value, list) else re.split(r'\n\s*\n', value) if isinstance(value, str) else []
    return [p for p in (_tidy(item) for item in items if isinstance(item, str)) if p]


def _titles(data):
    titles = {k: _tidy(data.get(k)) if isinstance(data.get(k), str) else '' for k in TITLE_KEYS}
    if titles['websiteTitle'] and (not titles['bbsTitle'] or len(titles['bbsTitle']) > 70):
        titles['bbsTitle'] = listing_rules.derive_bbs_title(titles['websiteTitle'])
    return titles


def parse_marketplace(text):
    """{'marketplace', 'websiteTitle', 'bbsTitle', 'bbsSubtitle'} from the first reply. Raises ValueError."""
    data = extract_json(text)
    if not isinstance(data, dict) or not isinstance(data.get('paragraphs'), list):
        raise ValueError('expected {"paragraphs": ["..."], "websiteTitle": "...", "bbsTitle": "...", "bbsSubtitle": "..."}')
    paragraphs = _paragraphs(data['paragraphs'])
    if not paragraphs:
        raise ValueError('the reply has no paragraphs')
    return {'marketplace': '\n\n'.join(paragraphs), **_titles(data)}


def parse_overview(text, keys):
    """{section key: text} from the second reply, for the given keys only. Raises ValueError."""
    data = extract_json(text)
    sections = data.get('sections') if isinstance(data, dict) else None
    if not isinstance(sections, dict):
        raise ValueError('expected {"sections": {"intro": "...", "operations": "..."}}')
    return {key: '\n\n'.join(_paragraphs(sections.get(key))) for key in keys}


def _content_problem(text, material):
    internal = INTERNAL_RE.search(text)
    if internal:
        return f'internal wording that buyers must not see: "{internal.group(0)}"'
    extra = unsupported(text, material)
    if extra:
        return 'figures or numbers that are not in the sources: ' + ', '.join(extra)
    return None


def marketplace_problem(deal, values, material, previous=None):
    """Why the Marketplace description and titles cannot be used, or None."""
    issues = listing_rules.check(deal, {'overview': {}, **values}, ('marketplace', 'titles'))
    blocking = listing_rules.blocking(issues)
    if blocking:
        return '; '.join(blocking[:3])
    problem = _content_problem('\n'.join([values['marketplace'], *(values[k] for k in TITLE_KEYS)]), material)
    if problem:
        return problem
    if previous:
        alike = listing_rules.similarity(previous.get('marketplace'), values['marketplace'])
        if alike >= listing_rules.SIMILARITY_LIMIT:
            return (f"it is {round(alike * 100)}% similar to the previous launch's Marketplace description; word it "
                    f'differently (below {round(listing_rules.SIMILARITY_LIMIT * 100)}%)')
    return None


def overview_problem(deal, marketplace, overview, material, sba, previous=None):
    """Why the Company Overview sections cannot be used, or None (empty required sections are left to the broker)."""
    issues = listing_rules.check(deal, {'marketplace': marketplace, 'overview': overview}, ('overview',))
    blocking = [m for m in listing_rules.blocking(issues) if not EMPTY_SECTION.match(m)]
    if blocking:
        return '; '.join(blocking[:3])
    if overview.get('sbaFinancing') and not sba:
        return 'the SBA Financing section must stay empty: the sources do not mention SBA financing'
    if listing_rules.URL_RE.search('\n'.join(overview.values())):
        return 'a web address appears; leave web addresses out'
    problem = _content_problem('\n'.join(overview.values()), material)
    if problem:
        return problem
    if previous:
        alike = listing_rules.similarity(listing_rules._overview_text(previous), '\n'.join(overview.values()))
        if alike >= listing_rules.SIMILARITY_LIMIT:
            return (f"it is {round(alike * 100)}% similar to the previous launch's Company Overview; word it differently")
    return None


def _guarded(parse, problem):
    def check(text):
        try:
            parsed = parse(text)
        except ValueError as exc:
            return str(exc) or 'not valid JSON'
        return problem(parsed)
    return check


# ---- the two calls -----------------------------------------------------------------------------------

def write_marketplace(deal, job, request, material, previous):
    payload = {'part': 'marketplace', **request}
    if previous:
        payload['previous'] = {'marketplace': previous.get('marketplace') or ''}
    prompt = 'Write the Marketplace description and titles of this listing.\n' + json.dumps(payload, ensure_ascii=False)
    text = ai_complete(KIND, prompt, system=SYSTEM_MARKETPLACE, deal=deal, job=job, agent='listing_writer',
                       confidential=True, use_cache=False,
                       validate=_guarded(parse_marketplace, lambda v: marketplace_problem(deal, v, material, previous)))
    return parse_marketplace(text)


def section_requests(deal, sba):
    sections = []
    for key, label, required in listing_rules.overview_sections(deal):
        if key == 'sbaFinancing' and not sba:
            continue
        guide = TRADITIONAL_MARKETING if key == 'digitalMarketing' and label != 'Digital Marketing & Traffic' else GUIDES[key]
        sections.append({'key': key, 'label': label, 'guide': guide})
    return sections


def write_overview(deal, job, request, material, marketplace, previous):
    sba = _mentions_sba(material)
    sections = section_requests(deal, sba)
    keys = [s['key'] for s in sections]
    payload = {'part': 'overview', **request, 'marketplace': marketplace, 'sections': sections, 'sba': sba}
    if previous:
        payload['previous'] = {k: v for k, v in (previous.get('overview') or {}).items() if v}
    prompt = 'Write the Company Overview of this listing.\n' + json.dumps(payload, ensure_ascii=False)

    def parse(text):
        return parse_overview(text, keys)
    text = ai_complete(KIND, prompt, system=SYSTEM_OVERVIEW, deal=deal, job=job, agent='listing_writer',
                       confidential=True, use_cache=False,
                       validate=_guarded(parse, lambda o: overview_problem(deal, marketplace, o, material, sba, previous)))
    written = parse(text)
    return {key: written.get(key, '') for key in listing_rules.OVERVIEW_KEYS}


# ---- the job -------------------------------------------------------------------------------------------

def _progress(job, **changes):
    job.checkpoint = {**job.checkpoint, **changes}
    Job.objects.filter(id=job.id).update(checkpoint=job.checkpoint, updated_at=timezone.now())


def run(job):
    from .listings import ListingError, broker_edited, previous_launch_values, save_draft

    deal = job.deal
    _progress(job, step='reading')
    request, material = sources(deal)
    if not request['cim']:
        raise JobFailed('The approved CIM has no text pages to write the listing from')
    previous = previous_launch_values(deal)
    _progress(job, step='marketplace')
    try:
        first = write_marketplace(deal, job, request, material, previous)
    except AiRejected as exc:
        raise JobFailed(f'the Marketplace description did not pass the checks ({_reason(exc)})')
    except AiBlocked as exc:
        raise JobBlocked(f'The AI could not write the listing: {_reason(exc)}')
    _progress(job, step='overview')
    missing = ''
    try:
        overview = write_overview(deal, job, request, material, first['marketplace'], previous)
    except AiBlocked as exc:  # keep the Marketplace description and titles; the broker writes the Overview
        overview = {key: '' for key in listing_rules.OVERVIEW_KEYS}
        missing = f' The Company Overview could not be written ({_reason(exc)}): write it, or regenerate the draft.'
    _progress(job, step='saving')
    latest = deal.listing_versions.order_by('-number').first()
    if broker_edited(latest) and (not job.checkpoint.get('replace') or latest.updated_at > job.created_at):
        raise JobFailed('the draft was edited while the AI was writing, so the edited text was kept. Use "Regenerate '
                        'draft" to replace it')
    try:
        listing, issues = save_draft(deal, {**first, 'overview': overview}, None,
                                     generated={'at': timezone.now().isoformat(), 'job': str(job.id)})
    except ListingError as exc:
        raise JobFailed(str(exc))
    left = len(listing_rules.blocking(issues))
    message = ('The AI wrote this draft from the approved CIM. Review and edit it before approval.' + missing
               + (f' {left} item{"s" if left != 1 else ""} still need{"" if left != 1 else "s"} your input.' if left else ''))
    return {**job.checkpoint, 'step': 'done', 'version': listing.number, 'message': message}


@handler(KIND)
def write(job):
    return run(job)


def latest_job(deal):
    return Job.objects.filter(kind=KIND, deal=deal).order_by('-created_at').first()


def writing(deal):
    return is_active(latest_job(deal))


def start(deal, replace=False, auto=False):
    """Queue a writer run (it runs at once in inline mode). Refused without a current approved CIM, while a run is
    going, and, unless `replace`, when the open draft holds someone's edits."""
    from .listings import ListingError, broker_edited, require_current_cim

    require_current_cim(deal)
    if writing(deal):
        raise ListingError('The listing draft is being written. Wait until it finishes (this page updates by itself).',
                           status=409)
    latest = deal.listing_versions.order_by('-number').first()
    if broker_edited(latest) and not replace:
        raise ListingError('The draft has edits. Replace it with a new AI draft? The edited text will be lost.',
                           status=409, confirm=True)
    count = Job.objects.filter(kind=KIND, deal=deal).count()
    job, created = create_job(kind=KIND, idempotency_key=f'listing-write:{deal.id}:{count + 1}', deal=deal)
    if created:
        job.checkpoint = {'step': 'queued', 'replace': bool(replace), 'auto': bool(auto)}
        job.save(update_fields=['checkpoint', 'updated_at'])
        enqueue(job)
        job.refresh_from_db()
    return job


def autostart(deal):
    """After APPROVE CIM: write the first draft when there is none, or when the open draft is the AI's untouched text
    (written from an earlier CIM). Never replaces anyone's edits or an approved listing. Off when
    settings.LISTING_AUTODRAFT is False."""
    from .listings import ListingError, broker_edited
    from .models import ListingVersion

    if not getattr(settings, 'LISTING_AUTODRAFT', True):
        return None
    latest = deal.listing_versions.order_by('-number').first()
    if latest is not None and (latest.status not in (ListingVersion.Status.DRAFT, ListingVersion.Status.READY)
                               or broker_edited(latest)):
        return None
    try:
        return start(deal, auto=True)
    except ListingError:
        return None


def writer_state(deal):
    """What Step 4 shows about the writer: {state, step, startedAt, finishedAt, message, auto}. state: off (never
    ran), queued, running, done, blocked or failed."""
    job = latest_job(deal)
    checkpoint = (job.checkpoint or {}) if job else {}
    if job is None:
        state, message = 'off', ''
    elif is_active(job):
        state, message = job.status, ''
    elif job.status == Job.Status.SUCCEEDED:
        state, message = 'done', checkpoint.get('message') or ''
    elif job.status == Job.Status.BLOCKED:
        state, message = 'blocked', job.error or 'The listing draft could not be written.'
    else:
        state = 'failed'
        message = (f'The listing draft could not be written: {job.error[:400]}' if job.error
                   else 'Writing stopped before it finished.')
    return {'state': state, 'step': checkpoint.get('step', ''), 'message': message, 'auto': bool(checkpoint.get('auto')),
            'startedAt': job.created_at.isoformat() if job else None,
            'finishedAt': job.finished_at.isoformat() if job and job.finished_at else None}


# ---- the "Ask AI to change" box ------------------------------------------------------------------------

def _clean_text(value):
    return str(value or '').replace('\r\n', '\n').strip()[:20000] if isinstance(value, str) else None


def propose_edit(deal, target, instruction, text):
    """The AI's version of one part of the draft, checked, for the broker to preview and apply. Nothing is saved.
    target: 'marketplace', 'titles' or an Overview section key. Returns {'target', 'preview', 'warnings'}."""
    from .listings import ListingError, payload, require_current_cim

    require_current_cim(deal)
    sections = {key for key, _, _ in listing_rules.overview_sections(deal)}
    target = str(target or '')
    if target not in EDIT_TARGETS and target not in sections:
        raise ListingError('Choose what to change: the Marketplace description, the titles or one Overview section.')
    instruction = ' '.join(str(instruction or '').split())
    if not instruction:
        raise ListingError('Tell the AI what to change.')
    if len(instruction) > MAX_INSTRUCTION:
        raise ListingError(f'Keep the instruction under {MAX_INSTRUCTION} characters.')
    if target == 'titles':
        if not isinstance(text, dict):
            raise ListingError('Send the three titles to change.')
        current = {k: ' '.join(str(text.get(k) or '').split())[:300] for k in TITLE_KEYS}
    else:
        current = _clean_text(text)
        if current is None:
            raise ListingError('Send the text to change.')

    latest = deal.listing_versions.order_by('-number').first()
    base = payload(latest) if latest else {'marketplace': '', 'overview': {k: '' for k in listing_rules.OVERVIEW_KEYS},
                                           **{k: '' for k in TITLE_KEYS}}

    def apply(values, change):
        values = {**values, 'overview': dict(values['overview'])}
        if target == 'titles':
            values.update(change)
        elif target == 'marketplace':
            values['marketplace'] = change
        else:
            values['overview'][target] = change
        return values

    parts = ('titles',) if target == 'titles' else ('marketplace',) if target == 'marketplace' else ('overview',)
    before = apply(base, current)
    known = set(listing_rules.blocking(listing_rules.check(deal, before, parts)))
    request, material = sources(deal)
    rules = _redactions(deal)
    sent = {k: redact(v, rules) for k, v in current.items()} if target == 'titles' else redact(current, rules)
    allowed = '\n'.join([material, json.dumps(current, ensure_ascii=False), instruction])

    def parse(reply):
        data = extract_json(reply)
        if not isinstance(data, dict):
            raise ValueError('expected a JSON object')
        if target == 'titles':
            titles = _titles(data)
            if not titles['websiteTitle']:
                raise ValueError('expected {"websiteTitle": "...", "bbsTitle": "...", "bbsSubtitle": "..."}')
            return titles
        paragraphs = _paragraphs(data.get('text'))
        if not paragraphs:
            raise ValueError('expected {"text": "..."}')
        return '\n\n'.join(paragraphs)

    def problem(change):
        after = apply(base, change)
        new = [m for m in listing_rules.blocking(listing_rules.check(deal, after, parts))
               if m not in known and not EMPTY_SECTION.match(m)]
        if new:
            return '; '.join(new[:3])
        written = '\n'.join(change.values()) if target == 'titles' else change
        return _content_problem(written, allowed)

    prompt = 'Change this part of the listing as instructed.\n' + json.dumps(
        {'part': 'titles' if target == 'titles' else 'text', 'target': target, 'instruction': instruction,
         'text': sent, 'facts': request}, ensure_ascii=False)
    try:
        reply = ai_complete(EDIT_KIND, prompt, system=SYSTEM_EDIT, deal=deal, agent='listing_writer', confidential=True,
                            use_cache=False, validate=_guarded(parse, problem))
    except AiRejected as exc:
        raise ListingError(f"The AI's change could not be used ({_reason(exc)}). Try again, or say it another way.",
                           status=409)
    except AiBlocked as exc:
        raise ListingError(str(exc), status=503)
    change = parse(reply)
    after = apply(base, change)
    warnings = [message for blocking, message in listing_rules.check(deal, after, parts)
                if not blocking or not EMPTY_SECTION.match(message)]
    preview = change if target == 'titles' else {target: change}
    return {'target': target, 'preview': preview, 'warnings': warnings}
