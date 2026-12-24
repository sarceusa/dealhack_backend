"""CIM versions: save pages -> build PPTX -> layout checks -> render PDF/page images -> approve (OM-03..08).

Every change makes a new version; approved versions are locked by a database trigger.
"""
import hashlib
import json
import re

from django.db import transaction
from django.utils import timezone

from dealhack.services.jobs import create_job
from dealhack.services.quality import enforce_publishable
from dealhack.tasks import JobBlocked, enqueue, handler
from deals.financials import current_review
from deals.storage import store_bytes
from operations.ai import AiBlocked, AiRejected, ai_complete

from .blocks import BlockError, clean_page
from .financial_pages import FinancialPageError, mismatched as financial_mismatches, rebuild as rebuild_financial
from .models import CimVersion, ReviewItem
from .modules import LIMITS_TEXT
from .outline import demo_answers
from .pptx_builder import (RENDERER_VERSION, TEMPLATE_KEY, brand_for, brand_problems, build_pptx, layout_findings, slide_map,
                           theme_for)
from .render import RenderUnavailable, pdf_to_pngs, pptx_to_pdf

MAX_PAGES = 80
# A whole-CIM revision rewrites the pages the editor picks, a few per AI call so each reply stays short.
REVISION_CHUNK = 3
# Correction categories from the prototype (G1.6.2 CORRECTION_CATEGORIES); used to classify revision requests.
CORRECTION_CATEGORIES = [
    ('Investment positioning', re.compile(r'(position|emphasi|narrative|story|angle|lead with)', re.I)),
    ('Financial presentation', re.compile(r'(revenue|ebitda|sde|margin|financial|chart|table|number|figure)', re.I)),
    ('Image & design', re.compile(r'(image|photo|design|color|colour|layout|font|cover|logo|spacing)', re.I)),
    ('Missing content section', re.compile(r'(add (a )?(section|page)|missing|include)', re.I)),
    ('Phrasing', re.compile(r'(word|phras|tone|sentence|rewrite|shorten|concise)', re.I)),
]
CATEGORY_NAMES = [name for name, _ in CORRECTION_CATEGORIES] + ['Writing style']
MIN_WAIVER_REASON = 10


def classify_correction(text):
    return next((name for name, pattern in CORRECTION_CATEGORIES if pattern.search(text or '')), 'Writing style')


# OWN-03: who a correction applies to. The broker can change the suggestion in the revision box.
SCOPES = [('company', 'This company only'), ('industry', 'This industry'), ('brand', 'This brand'),
          ('platform', 'Every CIM (platform)')]
SCOPE_VALUES = [value for value, _ in SCOPES]
FIGURE_RE = re.compile(r'\$\s?\d|\d\s?%|\b(?:19|20)\d{2}\b|\b\d[\d,.]*\s?(?:k|m|mm|million|thousand)\b', re.I)
INDUSTRY_RE = re.compile(r'\b(?:industry|industries|sector|niche|vertical)\b', re.I)
BRAND_RE = re.compile(r'\b(?:brand(?:ing|ed)?|logo|colou?rs?|fonts?|typefaces?|templates?|house style|letterhead|'
                      r'cover page)\b', re.I)
PLATFORM_RE = re.compile(r'\b(?:always|never|from now on|in future|every (?:cim|deal|listing|time|document)|'
                         r'(?:all|any) (?:cims?|deals?|listings?|documents?))\b', re.I)


def classify_scope(text, deal):
    """Suggested scope of a correction, without AI: the deal's own names or figures -> company; its industry or
    industry wording -> industry; brand styling -> brand; "always / never / every CIM" -> platform; else company."""
    from .listing_rules import _leaks

    text = text or ''
    if _leaks(deal, text) or FIGURE_RE.search(text):
        return 'company'
    industry = (deal.industry or '').strip()
    if INDUSTRY_RE.search(text) or (industry and industry.lower() != 'other' and re.search(
            r'(?<![\w])' + re.escape(industry) + r'(?![\w])', text, re.I)):
        return 'industry'
    if BRAND_RE.search(text):
        return 'brand'
    if PLATFORM_RE.search(text):
        return 'platform'
    return 'company'


PPTX_MIME = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
OPEN_STATES = (CimVersion.Status.QUEUED, CimVersion.Status.GENERATING, CimVersion.Status.QA,
               CimVersion.Status.READY, CimVersion.Status.FAILED)


class CimError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def update_financials(deal, user):
    """(version, [what changed]): the next version with only its financial pages and key figures redrawn from the approved
    financial review. The other pages keep their words, so no AI writes anything."""
    from .financial_pages import approved_review, synced

    cim = latest(deal)
    if cim is None:
        raise CimError('There is no CIM to update yet; start production first', status=409)
    if approved_review(deal) is None:
        raise CimError('Approve the financial review first: the CIM shows approved figures only', status=409)
    fields = {'slide', 'design', 'render_file_id'}
    pages, changed = synced([{k: v for k, v in page.items() if k not in fields} for page in cim.pages], deal, cim.financial_review)
    if not changed and cim.financial_review_id == current_review(deal).id:
        return cim, []
    return save_pages(deal, pages, user, notes='Financial pages updated from the approved review'), changed or ['Financial review version']


def financials_state(deal, cim):
    """How the version's financial pages stand against the approved review: 'none' (no approved review), 'current', 'changed' (a
    newer review was approved) or 'redraw' (the same figures, drawn by an earlier version of DealHack)."""
    from .financial_pages import approved_review

    review = approved_review(deal)
    if review is None:
        return 'none'
    if cim.financial_review_id != review.id:
        return 'changed'
    return 'redraw' if financial_mismatches(deal, cim.pages) else 'current'


def financials_current(deal, cim):
    """Whether the version shows the approved review as DealHack draws it now; None while no review is approved."""
    state = financials_state(deal, cim)
    return None if state == 'none' else state == 'current'


def latest(deal):
    return deal.cim_versions.order_by('-number').first()


def clean_pages(raw):
    """Canonical typed pages ({title, body, key?, section?, layout?, blocks?}); render data (slide, render_file_id) is
    dropped."""
    if not isinstance(raw, list) or not raw:
        raise CimError('pages must be a non-empty list')
    if len(raw) > MAX_PAGES:
        raise CimError(f'A CIM has at most {MAX_PAGES} pages')
    pages, keys = [], set()
    for number, page in enumerate(raw, start=1):
        if not isinstance(page, dict):
            raise CimError('Each page must be an object')
        try:
            cleaned = clean_page(page, number)
        except BlockError as exc:
            raise CimError(str(exc))
        if cleaned is None:
            continue
        if cleaned.get('key'):
            if cleaned['key'] in keys:
                raise CimError(f'Two pages use the key "{cleaned["key"]}"')
            keys.add(cleaned['key'])
        pages.append(cleaned)
    if not pages:
        raise CimError('Add at least one page with a title or body')
    return pages


def with_exhibits(pages, interview, deal=None):
    """The pages with the exhibits the seller's answers support (collateral.datasets), for a deck that has none yet: a new
    CIM, and an earlier version saved or restored in this renderer. Exhibits a deck has are the broker's to edit."""
    from .datasets import attach, has_exhibits, record_of
    from .market import market_of
    from .outline import _buyer_answers

    if interview is None or has_exhibits(pages) or not any(p.get('key') for p in pages):
        return pages
    answers = [{'question': q.prompt, 'answer': q.answer} for q in _buyer_answers(interview) if q.answer]
    return clean_pages(attach(pages, answers, record_of(pages), market_of(deal or interview.deal)))


@transaction.atomic
def save_pages(deal, pages, user, notes='', editor_round=0):
    """Create the next version from the pages and build its PowerPoint. Rendering runs as a job, then the Principal
    Editor's review (collateral.editor); `editor_round` counts the editor's automatic corrections behind this save.

    Production is deduplicated by input hash: saving the same pages and inputs again while the latest version is
    still in production or ready returns that version instead of rendering again. The hash covers the brand's
    colours and logo and the renderer version, so a brand or renderer change builds a new version.
    """
    if pages is None and latest(deal) is not None:
        pages = latest(deal).pages
    pages = clean_pages(pages)
    try:  # the financial pages' figures always come from the approved review
        pages = rebuild_financial(pages, deal)
    except FinancialPageError as exc:
        raise CimError(str(exc))
    review = current_review(deal)
    interview = deal.interviews.order_by('-created_at').first()
    from .datasets import record_of, refreshed

    pages, exhibit_problems = refreshed(with_exhibits(pages, interview), record_of(pages))
    interview_version = interview.versions.order_by('-number').first() if interview else None
    if review is None or interview_version is None:
        raise CimError('Enter the financials (and keep the interview) before saving CIM pages', status=409)
    previous = deal.cim_versions.select_for_update().order_by('-number')
    last = previous.first()
    from . import images as cim_images
    from .deck import deck_findings

    theme, brand = theme_for(deal.organization), brand_for(deal.organization)
    # The logo key names the logo's content (brands/<org>/logo-<sha>), so a new logo is a new input.
    source = json.dumps({'pages': pages, 'review': str(review.id), 'interview': str(interview_version.id),
                         'renderer': RENDERER_VERSION, 'theme': theme, 'logo': deal.organization.logo_key or '',
                         'brand': [brand['name'], brand['notice'], brand['about'], brand['contact'], brand['footer'],
                                   brand['sourceNotes']],
                         'synthetic': deal.is_synthetic,
                         'images': cim_images.signature(deal)}, sort_keys=True)
    source_hash = hashlib.sha256(source.encode()).hexdigest()
    if last and last.source_hash == source_hash and last.status in (CimVersion.Status.QA, CimVersion.Status.READY,
                                                                    CimVersion.Status.GENERATING) and not financial_mismatches(deal, last.pages):
        return last  # (a version whose financial pages an earlier DealHack drew is drawn again, even from the same inputs)
    previous.filter(status__in=OPEN_STATES).update(status=CimVersion.Status.SUPERSEDED)
    cim = CimVersion.objects.create(
        deal=deal, number=(last.number + 1) if last else 1, status=CimVersion.Status.GENERATING,
        financial_review=review, interview_version=interview_version, template_key=TEMPLATE_KEY,
        source_hash=source_hash, pages=pages, images=[list(i) for i in cim_images.signature(deal)],
    )
    pictures, picture_problems = cim_images.pictures_of(deal, pages)
    pptx, plan = build_pptx(deal, pages, {'deck': pictures}, theme, brand)
    slides = slide_map(plan)
    hidden = cim_images.unshown(deal, pages, pictures, plan)  # placed pictures the deck leaves out, and why (D94)
    cim.pages = [dict(page, slide=slides[number], design=plan[slides[number]]['design'], unshown=hidden.get(number, []))
                 for number, page in enumerate(pages, start=1)]
    cim.pptx_file = store_bytes(deal, pptx, f'{deal.code}_CIM_v{cim.number}.pptx', 'cim_pptx', PPTX_MIME, user)
    major = ReviewItem.Severity.MAJOR
    findings = [(page, message, ReviewItem.CheckType.VISUAL, major if 'would pass for' not in message else ReviewItem.Severity.MINOR)
                for page, message in layout_findings(plan) + picture_problems]
    findings += [(page, f'Page {page}: {message}', ReviewItem.CheckType.FINANCIAL, major) for page, message in exhibit_problems]
    findings += [(page, f"Picture {item['name']} is not shown: {item['reason']}.", ReviewItem.CheckType.VISUAL, major)
                 for page, items in hidden.items() for item in items]
    findings += [(page, message, ReviewItem.CheckType.VISUAL, ReviewItem.Severity.MINOR) for page, message in deck_findings(plan)]
    findings += [(None, message, ReviewItem.CheckType.EDITORIAL, severity) for severity, message in brand_problems(brand)]
    demo = 0 if deal.is_synthetic else demo_answers(deal)
    if demo:
        findings.append((None, f'{demo} interview answer{"s are" if demo > 1 else " is"} labelled as demonstration data, so this CIM '
                               'cannot present them as facts about a real company. Replace them with the seller\'s own answers, or tick '
                               '"Demonstration deal" in the deal intake, then press REGENERATE CIM.',
                         ReviewItem.CheckType.EDITORIAL, ReviewItem.Severity.CRITICAL))
    for page, message, check, severity in findings:
        ReviewItem.objects.create(deal=deal, cim=cim, page_number=page, kind=ReviewItem.Kind.FINDING, check_type=check,
                                  severity=severity, message=message, created_by=None)
    cim.status = CimVersion.Status.QA
    cim.save()
    if deal.stage in ('intake', 'interview'):
        deal.stage = 'cim'
        deal.save(update_fields=['stage', 'updated_at'])
    from .editor import slide_info

    job, _ = create_job(kind='cim_render', idempotency_key=f'cim-render:{cim.id}', deal=deal)
    # slideInfo: what the Principal Editor checks the rendered pages against.
    job.checkpoint = {'cim_id': str(cim.id), 'notes': notes[:500], 'slides': len(plan), 'slideInfo': slide_info(plan),
                      'editorRound': editor_round}
    job.save(update_fields=['checkpoint', 'updated_at'])
    enqueue(job)
    cim.refresh_from_db()
    return cim


@handler('cim_render')
def render(job):
    cim = CimVersion.objects.select_related('deal', 'pptx_file').get(id=job.checkpoint['cim_id'])
    if cim.status != CimVersion.Status.QA:
        return {**job.checkpoint, 'skipped': f'status {cim.status}'}
    from deals.storage import file_path

    try:
        pdf = pptx_to_pdf(file_path(cim.pptx_file).read_bytes())
    except RenderUnavailable as exc:
        raise JobBlocked(str(exc))
    images = pdf_to_pngs(pdf)
    deal = cim.deal
    with transaction.atomic():
        cim = CimVersion.objects.select_for_update().get(id=cim.id)
        cim.pdf_file = store_bytes(deal, pdf, f'{deal.code}_CIM_v{cim.number}.pdf', 'cim_pdf', 'application/pdf')
        pages = list(cim.pages)
        # Slide 0 is the cover. Each page records its first slide (page['slide']); versions built before the slide
        # map have one slide per page, so page n is slide n.
        expected = job.checkpoint.get('slides') or len(pages) + 1
        info = job.checkpoint.get('slideInfo') or []
        stored = [store_bytes(deal, png, f'{deal.code}_CIM_v{cim.number}_s{index + 1}.png', 'cim_page', 'image/png') for index, png in enumerate(images)]
        cim.slides = [{'file': str(f.id), **slide_entry(info, pages, index, deal)} for index, f in enumerate(stored)]
        for number, page in enumerate(pages, start=1):
            slide = page.get('slide', number)
            if slide < len(stored):
                page['render_file_id'] = str(stored[slide].id)
        if len(images) != expected:
            ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.FINDING, check_type=ReviewItem.CheckType.VISUAL,
                                      severity=ReviewItem.Severity.CRITICAL,
                                      message=f'Rendered {len(images)} slides; expected {expected}.')
        cim.pages = pages
        cim.save()  # still in QA: the Principal Editor's review makes it ready (collateral.editor)
    from .editor import start as start_review

    start_review(cim, job.checkpoint.get('editorRound', 0))
    return {**job.checkpoint, 'pdf': str(cim.pdf_file_id), 'images': len(images)}


SLIDE_LABELS = {'cover': 'Cover', 'notice': 'Important Notice', 'contents': 'Contents', 'divider': 'Section'}


def slide_entry(info, pages, index, deal):
    """{'page', 'kind', 'label'} of one rendered slide, from the plan the render was checked against."""
    spec = info[index] if index < len(info) else {}
    kind, number = spec.get('kind') or 'content', spec.get('page')
    if kind == 'about':
        return {'page': None, 'kind': kind, 'label': f'About {deal.organization.name}'}
    if not number or number > len(pages):
        return {'page': None, 'kind': kind, 'label': SLIDE_LABELS.get(kind, f'Slide {index + 1}')}
    page = pages[number - 1]
    if page.get('section') == 'Appendix':
        appendix = [i for i, s in enumerate(info) if s.get('page') and s['page'] <= len(pages) and pages[s['page'] - 1].get('section') == 'Appendix']
        return {'page': number, 'kind': 'appendix', 'label': f'Appendix {appendix.index(index) + 1} of {len(appendix)}' if index in appendix else 'Appendix'}
    before = info[index - 1].get('page') if index else None
    return {'page': number, 'kind': kind, 'label': (page.get('title') or 'Page') + (' (continued)' if before == number else '')}


def _lost(job):
    from dealhack.tasks import waiting_too_long

    return waiting_too_long(job)


def _job_state(job):
    from dealhack.tasks import waiting_too_long

    if waiting_too_long(job):  # queued, and its retry never came (D96): failed, with the reason, for Retry production
        from operations.progress import blocker

        return {'status': 'failed', 'error': blocker(job) if job.error else 'It did not start (the server restarted).',
                'attempts': job.attempts, 'escalated': False}
    # Retries are capped (Job.max_attempts, 3 by default); a failed or blocked job after that is escalated.
    escalated = job.status in ('failed', 'blocked') and job.attempts >= min(job.max_attempts or 3, 3)
    return {'status': job.status, 'error': job.error or '', 'attempts': job.attempts, 'escalated': escalated}


def render_state(cim):
    """The production of a version: its render, then the Principal Editor's review (a review that is blocked or failed
    is shown as production that is blocked or failed, with its own message, and is retried the same way)."""
    from operations.models import Job

    from .editor import job_for

    job = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first()
    if job is None:
        return {'status': 'none', 'error': '', 'attempts': 0, 'escalated': False}
    review = job_for(cim) if job.status == Job.Status.SUCCEEDED else None
    if review is not None and (review.status in (Job.Status.BLOCKED, Job.Status.FAILED) or _lost(review)):
        return {**_job_state(review), 'step': 'editor'}
    return _job_state(job)


# ---- revisions ---------------------------------------------------------------------------------

def _is_page_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def revision_problem(data, allowed):
    """Why an editor reply is unusable, or None. A reply is {"pages": [{"page": n, "body": "..."}]}, naming only
    pages in `allowed`, each once, none empty. No pages at all means there is nothing to change on them."""
    if not isinstance(data, dict) or not isinstance(data.get('pages'), list):
        return 'expected {"pages": [{"page": n, "body": "..."}]}'
    seen = set()
    for entry in data['pages']:
        if not isinstance(entry, dict) or not _is_page_number(entry.get('page')) or not isinstance(entry.get('body'), str):
            return 'each page must be {"page": n, "body": "..."}'
        number = entry['page']
        if number not in allowed:
            return f'the reply changed page {number}, which it was not asked to change'
        if number in seen:
            return f'the reply changed page {number} twice'
        if not entry['body'].strip():
            return f'the reply left page {number} empty'
        seen.add(number)
    return None


def scope_problem(data, allowed):
    """Why the editor's choice of pages is unusable, or None. A choice is {"pages": [n, ...]}."""
    if not isinstance(data, dict) or not isinstance(data.get('pages'), list) or not data['pages']:
        return 'expected {"pages": [n, ...]} with at least one page'
    for number in data['pages']:
        if not _is_page_number(number) or number not in allowed:
            return f'page {number} is not a page of this CIM'
    return None


def _checker(problem, allowed):
    def check(text):
        try:
            data = json.loads(text)
        except ValueError:
            return 'not valid JSON'
        return problem(data, allowed)
    return check


def _page_in_text(instruction, count):
    match = re.search(r'\bpage\s*(\d+)', instruction, re.I)
    if match and 1 <= int(match.group(1)) <= count:
        return int(match.group(1))
    return None


@transaction.atomic
def request_revision(deal, instruction, user, category=None, page=None, infer_page=False, scope=None):
    """Queue a revision. `page` (1-based) limits it to that page; without it the whole CIM is in scope and the
    editor picks the pages the instruction affects. `infer_page` (callers that send no page field) takes the
    page from "page N" in the instruction, as before. `scope` (company, industry, brand, platform) is the broker's
    choice; without it classify_scope suggests one."""
    instruction = (instruction or '').strip()
    if len(instruction) < 5:
        raise CimError('Describe the change in a few words')
    if category and category not in CATEGORY_NAMES:
        raise CimError(f'category must be one of: {", ".join(CATEGORY_NAMES)}')
    if scope and scope not in SCOPE_VALUES:
        raise CimError(f'scope must be one of: {", ".join(SCOPE_VALUES)}')
    category = category or classify_correction(instruction)
    scope = scope or classify_scope(instruction, deal)
    cim = latest(deal)
    if cim is None:
        raise CimError('Save CIM pages before requesting revisions', status=409)
    if page is not None and (not _is_page_number(page) or not 1 <= page <= len(cim.pages)):
        raise CimError(f'page must be a page number from 1 to {len(cim.pages)}, or left out for the whole CIM')
    if page is None and infer_page:
        page = _page_in_text(instruction, len(cim.pages))
    item = ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.REVISION, message=instruction[:4000],
                                     page_number=page, created_by=user, category=category, scope=scope)
    job, _ = create_job(kind='cim_revision', idempotency_key=f'cim-revision:{item.id}', deal=deal)
    job.checkpoint = {'review_item_id': str(item.id)}
    job.save(update_fields=['checkpoint', 'updated_at'])
    enqueue(job)
    return item


def revision_error(item):
    """Why a revision request was not applied (the error of its job)."""
    from operations.models import Job

    job = Job.objects.filter(idempotency_key=f'cim-revision:{item.id}').first()
    return (job.error if job and job.error else 'the AI step could not run').rstrip('.')


def revision_notice(item):
    """What the broker is told about an applied revision: the version it made and the pages that could not be changed."""
    from operations.models import Job

    job = Job.objects.filter(idempotency_key=f'cim-revision:{item.id}').first()
    done = (job.checkpoint or {}) if job else {}
    if not done.get('new_version'):
        return 'Revision applied as a new version.'
    left, also = done.get('not_changed') or [], done.get('done') or []
    return (f"Revision applied as version {done['new_version']}" + (f": {'; '.join(also)}" if also else '')
            + (f", except {'; '.join(left)}." if left else '.'))


REVISE_PROMPT = ('Revise these CIM pages as the instruction asks. Return JSON {"pages": [{"page": n, "body": "..."}]} '
                 'with only the pages you changed. Do what the instruction asks and leave the rest of the page as it is. New '
                 'content comes only from the page\'s "facts" (a fact marked as an estimate is attributed to management); every '
                 'figure is written exactly as given. A page '
                 'whose body has "## Cards", "## Figures", "## Steps", "## Timeline", "## Chart", "## Table" or "## Takeaway" '
                 'lines keeps that form: one "• Title: text" line per card, step or milestone, "• value | label | note" per '
                 'figure, "• label | value" per chart item, "| a | b |" per table row and "Label: text" for the takeaway. '
                 'Keep about the same length: the page must still fit its slide. ' + LIMITS_TEXT + ' When a page has "refused", '
                 'that is why your last text for it could not be used: write it again without that problem. When nothing on '
                 'these pages needs the change, return {"pages": []}.')
NO_CHANGE = 'The AI found no text to change. Say which words or facts to change'


# D107: whatever the broker writes, the AI first works out what it is about and answers with actions from a fixed menu,
# which the code checks and carries out: page wording, a page title, a fact on the opening page, a picture or the logo; or
# why it cannot be done and where it is changed instead.
PLAN_PROMPT = ('A broker asks for a change to their CIM (a confidential information memorandum). Work out what the request is '
               'about and return the actions that carry it out, as JSON {"actions": [...]} only. Actions: '
               '{"type": "text", "pages": [n, ...]} rewrites the wording (body text) of these pages; '
               '{"type": "title", "page": n, "title": "..."} gives page n a new title, as short as the others; '
               '{"type": "fact", "label": "...", "value": "..."} changes a fact shown on the opening page (its "facts"), '
               'value "" hides it, a value has at most 44 characters; '
               '{"type": "picture", "place": "logo" or "cover" or "page:n", "file": "<picture id>" or null} puts one of the '
               'deal\'s pictures (by its id) in that place, or takes the picture out with null; with "from": "website" instead '
               'of "file" it takes the company\'s own logo or picture from its website; '
               '{"type": "cannot", "reason": "..."} says in one sentence for the broker what cannot be done and where it is '
               'changed instead (figures and charts come from the approved financial review: "Edit figures"; layouts are '
               'chosen automatically). Use the fewest actions that do what was asked, at most 6. When "page" is given, text '
               'and title actions are for that page only.')
MAX_ACTIONS = 6
PLACE_RE = re.compile(r'^(?:logo|cover|page:(\d+))$')
MAX_TITLE_WORDS, MAX_TITLE_CHARS = 14, 90


def plan_problem(data, allowed, files, page=None):
    """Why a plan reply is unusable, or None. `allowed`: the page numbers; `files`: ids of the deal's pictures; `page`: the
    page a one-page request is for."""
    actions = data.get('actions') if isinstance(data, dict) else None
    if not isinstance(actions, list) or not actions:
        return 'expected {"actions": [...]} with at least one action'
    if len(actions) > MAX_ACTIONS:
        return f'use at most {MAX_ACTIONS} actions'

    def on_page(number):
        if not _is_page_number(number) or number not in allowed:
            return f'page {number} is not a page of this CIM'
        if page and number != page:
            return f'this request is for page {page} only, not page {number}'
        return None
    for action in actions:
        kind = action.get('type') if isinstance(action, dict) else None
        if kind == 'text':
            numbers = action.get('pages')
            if not isinstance(numbers, list) or not numbers:
                return 'a text action needs "pages": [n, ...]'
            problem = next((p for p in map(on_page, numbers) if p), None)
        elif kind == 'title':
            problem = on_page(action.get('page')) or (None if isinstance(action.get('title'), str) and action['title'].strip()
                                                      else 'a title action needs a "title"')
        elif kind == 'fact':
            label, value = action.get('label'), action.get('value')
            problem = ('a fact needs a "label" of at most 30 characters' if not isinstance(label, str) or not label.strip() or len(label) > 30
                       else 'a fact "value" is text of at most 44 characters ("" hides the fact)' if not isinstance(value, str) or len(value) > 44
                       else None)
        elif kind == 'picture':
            place = action.get('place')
            match = PLACE_RE.match(place) if isinstance(place, str) else None
            problem = ('"place" must be "logo", "cover" or "page:n"' if not match
                       else f'page {match.group(1)} is not a page of this CIM' if match.group(1) and int(match.group(1)) not in allowed
                       else None if action.get('from') == 'website'
                       else 'a picture action needs "file" (a picture id, or null) or "from": "website"' if 'file' not in action
                       else f'file {action["file"]} is not one of this deal\'s pictures' if action['file'] is not None and action['file'] not in files
                       else None)
        elif kind == 'cannot':
            problem = None if isinstance(action.get('reason'), str) and len(action['reason'].strip()) >= 5 else 'a "cannot" action needs a "reason"'
        else:
            problem = f'unknown action type {kind!r}'
        if problem:
            return problem
    return None


def _pictures_of(deal):
    from deals.models import StoredFile

    return list(StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True)
                .order_by('created_at')[:40])


def _plan(item, pages, deal, job):
    """The actions that carry out the request (D107)."""
    from . import images as cim_images
    from .deck import facts_for

    pictures = _pictures_of(deal)
    facts = facts_for(deal, pages)
    context = {
        'instruction': item.message, 'page': item.page_number,
        'pages': [{'page': n, 'title': p.get('title', ''), 'excerpt': (p.get('body') or '')[:300]} for n, p in enumerate(pages, start=1)],
        'facts': [{'label': label, 'value': value} for label, value in facts], 'website': deal.website or '',
        'pictures': [{'id': str(s.id), 'name': s.original_name or 'picture', 'source': s.source_platform or '',
                      'place': cim_images.use_label(s.cim_use, pages) if s.cim_use else '', 'logo': bool((s.provenance or {}).get('logo'))}
                     for s in pictures]}
    from .writer import _reason

    allowed, files = set(range(1, len(pages) + 1)), {str(s.id) for s in pictures}
    prompt = PLAN_PROMPT + '\n' + json.dumps(context, ensure_ascii=False)
    check = _checker(lambda data, pages_: plan_problem(data, pages_, files, item.page_number), allowed)
    try:
        text = ai_complete('cim_revision_plan', prompt, deal=deal, job=job, agent='editor', confidential=True, validate=check)
    except AiRejected as exc:  # sent back once with its problem (a request from the page makes one call per attempt)
        text = ai_complete('cim_revision_plan', f'{prompt}\n\nYour previous reply could not be used: {_reason(exc)}. '
                           'Reply again in the same format and fix this.', deal=deal, job=job, agent='editor', confidential=True,
                           validate=check)
    return json.loads(text)['actions']


def _title_problem(title):
    if len(title) > MAX_TITLE_CHARS or len(title.split()) > MAX_TITLE_WORDS:
        return f'the new title is too long for its slide (at most {MAX_TITLE_WORDS} words)'
    return None


def _place_picture(deal, action, pages):
    """Carry out a picture action; returns what was done, in words. Raises images.ImageError."""
    from deals.models import StoredFile

    from . import autopicture
    from . import images as cim_images

    place = action['place']
    where = cim_images.use_label(cim_images.parse_use(place, pages), pages) if place != cim_images.LOGO else 'the logo'
    if action.get('from') == 'website':
        stored = autopicture.site_picture(deal, logo=place == cim_images.LOGO)
        if stored is None:
            raise cim_images.ImageError("the company's website has no usable " + ('logo' if place == cim_images.LOGO else 'picture'))
    elif action.get('file') is None:
        use = cim_images.parse_use(place, pages)
        stored = StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True, cim_use=use).first()
        if stored is None:
            raise cim_images.ImageError(f'there is no picture on {where} to take out')
        cim_images.set_placement(deal, stored, '', '', '', pages)
        return f'picture taken off {where}'
    else:
        stored = StoredFile.objects.get(deal=deal, id=action['file'])
    if stored.source_platform not in cim_images.SOURCES:
        raise cim_images.ImageError(f'say where {stored.original_name or "this picture"} comes from in Images first')
    cim_images.set_placement(deal, stored, place, stored.source_platform, stored.license_name, pages)
    return f'{where} set to {stored.original_name or "the chosen picture"}'


def _rewrite(item, pages, numbers, deal, job):
    """({page number: body}, {page number: why it was refused}) for a few pages. The pages of a reply are checked one by one:
    those that pass are kept, and the refused ones are sent back once on their own, each with its reason."""
    from .editor import page_facts, revision_fit
    from .writer import _reason

    facts = page_facts(deal, [(n, pages[n - 1]) for n in numbers])
    fit = revision_fit(deal, pages, numbers, item.message)
    good, refused = {}, {}

    def ask(asked):
        shape = _checker(revision_problem, set(asked))
        prompt = REVISE_PROMPT + '\n' + json.dumps({'instruction': item.message, 'pages': [
            {'page': n, 'title': pages[n - 1].get('title', ''), 'body': pages[n - 1].get('body', ''),
             **({'facts': facts[n]} if facts.get(n) else {}), **({'refused': refused[n]} if n in refused else {})}
            for n in asked]}, ensure_ascii=False)

        def check(reply):
            problem = shape(reply)
            if problem:
                return problem
            problems = []
            for entry in json.loads(reply)['pages']:
                number, why = entry['page'], fit({'pages': [entry]})
                if why:
                    problems.append(why)
                    if number not in good:
                        refused[number] = re.sub(rf'^page {number}\b:?\s*', '', why)
                else:
                    good[number] = entry['body']
                    refused.pop(number, None)
            return '; '.join(problems) or None
        ai_complete('cim_revision', prompt, deal=deal, job=job, agent='editor', confidential=True, validate=check)

    try:
        ask(numbers)
    except AiRejected as exc:
        if not good and not refused:  # no reply could be read
            refused.update({n: _reason(exc) for n in numbers})
        if refused:
            try:
                ask(sorted(refused))
            except AiBlocked:  # refused again, or no more calls now: these pages stay as they are
                pass
    return good, refused


@handler('cim_revision')
def revise(job):
    """Targeted change (OM-08), carried out as the AI's plan says (D107): page wording (a few pages at a time), a page title,
    a fact on the opening page, a picture or the logo. A one-page request changes that page's text and title only. It
    always builds on the latest version, so a request queued before other edits never undoes them. What could not be done
    is named (a page the AI could not write well stays as it is); the rest is still applied as one new version."""
    from . import images as cim_images
    from .writer import _reason

    item = ReviewItem.objects.select_related('deal').get(id=job.checkpoint['review_item_id'])
    if item.status != ReviewItem.Status.OPEN:
        return {**job.checkpoint, 'skipped': item.status}
    deal = item.deal
    cim = latest(deal)
    pages = [dict(p) for p in cim.pages]

    def named(number, why):
        return f"page {number} ({pages[number - 1].get('title') or 'untitled'}): {why.rstrip('.')}"
    try:
        if item.page_number and not 1 <= item.page_number <= len(pages):
            raise AiBlocked(f'page {item.page_number} is no longer in the CIM (version {cim.number} has {len(pages)} pages)')
        actions = _plan(item, pages, deal, job)
        targets = sorted({n for a in actions if a['type'] == 'text' for n in a['pages']})
        changes, refused = {}, {}
        for start in range(0, len(targets), REVISION_CHUNK):
            good, bad = _rewrite(item, pages, targets[start:start + REVISION_CHUNK], deal, job)
            changes.update(good)
            refused.update(bad)
        changes = {n: body for n, body in changes.items() if body.strip() != (pages[n - 1].get('body') or '').strip()}
        for number, body in changes.items():
            pages[number - 1]['body'] = body
        done, left = [], [named(n, refused[n]) for n in sorted(refused)]
        for action in actions:
            if action['type'] == 'title':
                number, title = action['page'], ' '.join(action['title'].split())
                problem = _title_problem(title)
                if problem:
                    left.append(named(number, problem))
                elif title != pages[number - 1].get('title'):
                    pages[number - 1]['title'] = title
                    done.append(f'page {number} title is now "{title}"')
            elif action['type'] == 'fact':
                at = next((i for i, p in enumerate(pages) if p.get('key') == 'executive-summary'), None)
                label, value = ' '.join(action['label'].split()), ' '.join(action['value'].split())
                if at is None:
                    left.append(f'the {label} fact: this CIM has no opening page with facts')
                    continue
                pages[at]['fact_edits'] = {**(pages[at].get('fact_edits') or {}), label: value}
                done.append(f'page {at + 1} facts ({label} ' + (f'shown as {value})' if value else 'hidden)'))
            elif action['type'] == 'picture':
                try:
                    done.append(_place_picture(deal, action, pages))
                except cim_images.ImageError as exc:
                    left.append(str(exc).rstrip('.'))
            elif action['type'] == 'cannot':
                left.append(action['reason'].strip().rstrip('.'))
        if not changes and not done:
            raise AiBlocked('; '.join(left) if left else NO_CHANGE)
    except AiBlocked as exc:  # not applied: shown as such, and the broker can send the request again
        ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.REJECTED)
        raise JobBlocked(_reason(exc))
    new = save_pages(deal, pages, None, notes=f'Revision: {item.message[:200]}')
    for number in sorted(refused):
        ReviewItem.objects.create(deal=deal, cim=new, kind=ReviewItem.Kind.FINDING, severity=ReviewItem.Severity.MINOR,
                                  check_type=ReviewItem.CheckType.EDITORIAL, page_number=number,
                                  message=f'The revision "{item.message[:200]}" was not applied to {named(number, refused[number])}.')
    ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.FIXED)
    return {**job.checkpoint, 'new_version': new.number, 'pages': sorted(changes), 'not_changed': left, 'done': done}


# ---- QA waivers ------------------------------------------------------------------------------

@transaction.atomic
def waive_finding(deal, finding_id, reason, user):
    """Waive one open Major finding on the latest version. Critical findings can never be waived (also a
    database constraint); only the deal's assigned broker may waive, and the reason is recorded."""
    cim = latest(deal)
    item = cim.review_items.select_for_update().filter(id=finding_id, kind=ReviewItem.Kind.FINDING).first() if cim else None
    if item is None:
        raise CimError('That finding is not on the latest CIM version', status=404)
    if item.severity == ReviewItem.Severity.CRITICAL:
        raise CimError('Critical findings cannot be waived; fix the page and save a new version', status=409)
    if item.severity != ReviewItem.Severity.MAJOR:
        raise CimError('Only Major findings need a waiver; Minor and Info findings do not block approval')
    if item.status != ReviewItem.Status.OPEN:
        raise CimError(f'This finding is already {item.status}', status=409)
    if user.id != deal.broker_id:
        raise CimError('Only the assigned broker can waive a finding', status=403)
    reason = (reason or '').strip()
    if len(reason) < MIN_WAIVER_REASON:
        raise CimError('Explain why this finding is acceptable (at least 10 characters)')
    item.status, item.waived_by, item.waiver_reason = ReviewItem.Status.WAIVED, user, reason[:2000]
    item.save()
    return item


@transaction.atomic
def restore(deal, number, user):
    """A new version with an earlier version's pages. Nothing is overwritten: the earlier version and every version since
    stay, an approved one included, and the new version is rendered, reviewed and approved like any other."""
    source = deal.cim_versions.filter(number=number).first()
    if source is None:
        raise CimError('That CIM version does not exist', status=404)
    current = latest(deal)
    if current.id == source.id:
        raise CimError(f'Version {number} is already the latest version', status=409)
    fields = {'slide', 'design', 'render_file_id'}
    pages = [{k: v for k, v in page.items() if k not in fields} for page in source.pages]
    return save_pages(deal, pages, user, notes=f'Restored from version {number}')


# ---- approval ----------------------------------------------------------------------------------

@transaction.atomic
def approve(deal, user, readiness):
    if not readiness['canStartCim']:
        raise CimError('The submitted interview and reconciled financials are required before approval', status=409)
    cim = latest(deal)
    if cim is None or cim.status != CimVersion.Status.READY:
        state = cim.status if cim else 'missing'
        raise CimError(f'The latest CIM version is not ready for approval (status: {state}). '
                       'It must be rendered and checked first.', status=409)
    if not any(p.get('body') for p in cim.pages):
        raise CimError('The CIM has no page content')
    if cim.financial_review_id != current_review(deal).id:
        raise CimError('Financials changed after this version was built. Save the pages again to rebuild.', status=409)
    stale = financial_mismatches(deal, cim.pages)
    if stale:
        raise CimError(f'The financial pages ({", ".join(f"page {n}" for n in stale)}) were drawn by an earlier version of DealHack. '
                       'Press Update financial pages to draw them again from the approved figures.', status=409)
    from django.core.exceptions import ValidationError

    try:
        enforce_publishable(cim)
    except ValidationError as exc:
        raise CimError(' '.join(exc.messages), status=409)
    majors = list(cim.review_items.filter(kind=ReviewItem.Kind.FINDING, status=ReviewItem.Status.OPEN,
                                          severity=ReviewItem.Severity.MAJOR))
    if majors:
        raise CimError(f'{len(majors)} open Major finding(s) must be fixed or waived with a reason before approval: '
                       + '; '.join(m.message[:120] for m in majors[:3]), status=409)
    deal.cim_versions.filter(status=CimVersion.Status.APPROVED).update(status=CimVersion.Status.SUPERSEDED)
    cim.status = CimVersion.Status.APPROVED
    cim.approved_by = user
    cim.approved_at = timezone.now()
    cim.save()
    deal.stage = 'listing'
    deal.save(update_fields=['stage', 'updated_at'])
    return cim


# ---- automatic first draft (phase 4) --------------------------------------------------------------

def autodraft_ready(deal):
    """True when the first CIM should be queued: the seller submitted the interview, the financial review is
    approved and current, and no CIM version exists yet. Off when settings.CIM_AUTODRAFT is False."""
    from django.conf import settings

    if not getattr(settings, 'CIM_AUTODRAFT', True):
        return False
    if deal.cim_versions.exists():
        return False
    interview = deal.interviews.order_by('-created_at').first()
    review = current_review(deal)
    from deals.financials import fingerprint

    return bool(interview and interview.status == 'submitted' and review and review.approved_at
                and review.approved_hash == fingerprint(review))


def queue_autodraft(deal):
    """Queue the first CIM draft once both approvals exist. Idempotent: one job per approved financial version."""
    if not autodraft_ready(deal):
        return None
    review = current_review(deal)
    job, created = create_job(kind='cim_autodraft', idempotency_key=f'cim-auto:{deal.id}:{review.id}', deal=deal)
    if created:
        enqueue(job)
    return job


def draft_pages(plan):
    """The page fields of a composition plan (its reasons and source counts stay out of the CIM)."""
    fields = ('key', 'title', 'section', 'layout', 'body', 'blocks', 'points', 'snapshot', 'sources_note', 'template',
              'lede', 'numbered', 'estimates', 'footnote')
    return [{k: p[k] for k in fields if k in p} for p in plan['pages']]


@handler('cim_autodraft')
def autodraft(job):
    """The first CIM, written by the AI writer (collateral.writer) as soon as both approvals exist."""
    from .writer import run

    deal = job.deal
    if deal.cim_versions.exists():
        return {**job.checkpoint, 'skipped': 'a CIM version already exists'}
    return run(job, 'Automatic first draft, written by the AI writer')


def retry_render(deal):
    """Run a blocked or failed render of the latest version again (e.g. after LibreOffice was installed), or its
    blocked or failed Principal Editor review."""
    from operations.models import Job

    from .editor import job_for

    cim = latest(deal)
    if cim is None:
        raise CimError('There is no CIM version to render', status=404)
    job = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first()
    review = job_for(cim) if job is not None and job.status == Job.Status.SUCCEEDED else None
    if review is not None and (review.status in (Job.Status.BLOCKED, Job.Status.FAILED) or _lost(review)):
        job = review
    from dealhack.tasks import waiting_too_long

    if job is None or (job.status not in (Job.Status.BLOCKED, Job.Status.FAILED) and not waiting_too_long(job)):
        raise CimError('The latest version is not blocked or failed; nothing to retry', status=409)
    if cim.status not in (CimVersion.Status.QA,):
        raise CimError(f'Version {cim.number} is {cim.status}; only a version waiting for its PDF can be re-rendered', status=409)
    job.status, job.error = Job.Status.QUEUED, None
    job.max_attempts = max(job.max_attempts, job.attempts + 1)
    job.save(update_fields=['status', 'error', 'max_attempts', 'updated_at'])
    enqueue(job)
    job.refresh_from_db()
    return cim, job
