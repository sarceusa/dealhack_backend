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
from operations.ai import AiBlocked, ai_complete

from .blocks import BlockError, clean_page
from .financial_pages import FinancialPageError, mismatched as financial_mismatches, rebuild as rebuild_financial
from .models import CimVersion, ReviewItem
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
    interview_version = interview.versions.order_by('-number').first() if interview else None
    if review is None or interview_version is None:
        raise CimError('Enter the financials (and keep the interview) before saving CIM pages', status=409)
    previous = deal.cim_versions.select_for_update().order_by('-number')
    last = previous.first()
    from . import images as cim_images

    theme, brand = theme_for(deal.organization), brand_for(deal.organization)
    # The logo key names the logo's content (brands/<org>/logo-<sha>), so a new logo is a new input.
    source = json.dumps({'pages': pages, 'review': str(review.id), 'interview': str(interview_version.id),
                         'renderer': RENDERER_VERSION, 'theme': theme, 'logo': deal.organization.logo_key or '',
                         'brand': [brand['name'], brand['notice'], brand['about']],
                         'images': cim_images.signature(deal)}, sort_keys=True)
    source_hash = hashlib.sha256(source.encode()).hexdigest()
    if last and last.source_hash == source_hash and last.status in (CimVersion.Status.QA, CimVersion.Status.READY,
                                                                    CimVersion.Status.GENERATING):
        return last
    previous.filter(status__in=OPEN_STATES).update(status=CimVersion.Status.SUPERSEDED)
    cim = CimVersion.objects.create(
        deal=deal, number=(last.number + 1) if last else 1, status=CimVersion.Status.GENERATING,
        financial_review=review, interview_version=interview_version, template_key=TEMPLATE_KEY,
        source_hash=source_hash, pages=pages, images=[list(i) for i in cim_images.signature(deal)],
    )
    pictures, picture_problems = cim_images.prepare(deal, pages)
    pptx, plan = build_pptx(deal, pages, pictures, theme, brand)
    slides = slide_map(plan)
    cim.pages = [dict(page, slide=slides[number]) for number, page in enumerate(pages, start=1)]
    cim.pptx_file = store_bytes(deal, pptx, f'{deal.code}_CIM_v{cim.number}.pptx', 'cim_pptx', PPTX_MIME, user)
    findings = [(page, message, ReviewItem.CheckType.VISUAL) for page, message in layout_findings(plan) + picture_problems]
    findings += [(None, message, ReviewItem.CheckType.EDITORIAL) for message in brand_problems(brand)]
    for page, message, check in findings:
        ReviewItem.objects.create(deal=deal, cim=cim, page_number=page, kind=ReviewItem.Kind.FINDING, check_type=check,
                                  severity=ReviewItem.Severity.MAJOR, message=message, created_by=None)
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
        for number, page in enumerate(pages, start=1):
            slide = page.get('slide', number)
            if slide < len(images):
                image = store_bytes(deal, images[slide], f'{deal.code}_CIM_v{cim.number}_p{number}.png', 'cim_page', 'image/png')
                page['render_file_id'] = str(image.id)
        if len(images) != expected:
            ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.FINDING, check_type=ReviewItem.CheckType.VISUAL,
                                      severity=ReviewItem.Severity.CRITICAL,
                                      message=f'Rendered {len(images)} slides; expected {expected}.')
        cim.pages = pages
        cim.save()  # still in QA: the Principal Editor's review makes it ready (collateral.editor)
    from .editor import start as start_review

    start_review(cim, job.checkpoint.get('editorRound', 0))
    return {**job.checkpoint, 'pdf': str(cim.pdf_file_id), 'images': len(images)}


def _job_state(job):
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
    if review is not None and review.status in (Job.Status.BLOCKED, Job.Status.FAILED):
        return {**_job_state(review), 'step': 'editor'}
    return _job_state(job)


# ---- revisions ---------------------------------------------------------------------------------

def _is_page_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def revision_problem(data, allowed):
    """Why an editor reply is unusable, or None. A reply is {"pages": [{"page": n, "body": "..."}]}, naming only
    pages in `allowed`, each once, none empty."""
    if not isinstance(data, dict) or not isinstance(data.get('pages'), list) or not data['pages']:
        return 'expected {"pages": [{"page": n, "body": "..."}]} with at least one page'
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


# A request about the pictures (revisions only rewrite text; pictures are replaced in the Images panel).
PICTURE_REQUEST = re.compile(r'\b(?:image|images|picture|pictures|photo|photos|photograph|img)\b', re.I)


@transaction.atomic
def request_revision(deal, instruction, user, category=None, page=None, infer_page=False, scope=None):
    """Queue a revision. `page` (1-based) limits it to that page; without it the whole CIM is in scope and the
    editor picks the pages the instruction affects. `infer_page` (callers that send no page field) takes the
    page from "page N" in the instruction, as before. `scope` (company, industry, brand, platform) is the broker's
    choice; without it classify_scope suggests one."""
    instruction = (instruction or '').strip()
    if len(instruction) < 5:
        raise CimError('Describe the change in a few words')
    if PICTURE_REQUEST.search(instruction):
        raise CimError('Revisions change the text. To change a picture, open Images and replace or remove it (a new '
                       'version is built); to change how a page reads, describe the text.')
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


SCOPE_PROMPT = ('Choose the CIM pages this instruction changes. Return JSON {"pages": [n, ...]} only, '
                'using the page numbers given.')
REVISE_PROMPT = ('Revise these CIM pages as the instruction asks. Return JSON {"pages": [{"page": n, "body": "..."}]} '
                 'with only the pages you changed. Keep every figure exactly as written and add no new facts.')


def _scope(item, pages, deal, job):
    if len(pages) == 1:
        return [1]
    allowed = set(range(1, len(pages) + 1))
    prompt = SCOPE_PROMPT + '\n' + json.dumps({'instruction': item.message, 'pages': [
        {'page': n, 'title': p.get('title', ''), 'excerpt': (p.get('body') or '')[:400]} for n, p in enumerate(pages, start=1)]})
    text = ai_complete('cim_revision_scope', prompt, deal=deal, job=job, agent='editor', confidential=True,
                       validate=_checker(scope_problem, allowed))
    return sorted(set(json.loads(text)['pages']))


def _rewrite(item, pages, numbers, deal, job):
    prompt = REVISE_PROMPT + '\n' + json.dumps({'instruction': item.message, 'pages': [
        {'page': n, 'title': pages[n - 1].get('title', ''), 'body': pages[n - 1].get('body', '')} for n in numbers]})
    text = ai_complete('cim_revision', prompt, deal=deal, job=job, agent='editor', confidential=True,
                       validate=_checker(revision_problem, set(numbers)))
    return {entry['page']: entry['body'] for entry in json.loads(text)['pages']}


@handler('cim_revision')
def revise(job):
    """Targeted change (OM-08). A request for one page rewrites that page; a whole-CIM request lets the editor
    pick the affected pages, rewritten a few at a time. It always builds on the latest version, so a request
    queued before other edits never undoes them. Only page text changes: titles, layouts and blocks stay."""
    item = ReviewItem.objects.select_related('deal').get(id=job.checkpoint['review_item_id'])
    if item.status != ReviewItem.Status.OPEN:
        return {**job.checkpoint, 'skipped': item.status}
    deal = item.deal
    cim = latest(deal)
    pages = [dict(p) for p in cim.pages]
    try:
        if item.page_number and not 1 <= item.page_number <= len(pages):
            raise AiBlocked(f'page {item.page_number} is no longer in the CIM (version {cim.number} has {len(pages)} pages)')
        targets = [item.page_number] if item.page_number else _scope(item, pages, deal, job)
        changes = {}
        for start in range(0, len(targets), REVISION_CHUNK):
            changes.update(_rewrite(item, pages, targets[start:start + REVISION_CHUNK], deal, job))
    except AiBlocked as exc:  # not applied: shown as such, and the broker can send the request again
        ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.REJECTED)
        raise JobBlocked(str(exc))
    for number, body in changes.items():
        pages[number - 1]['body'] = body
    new = save_pages(deal, pages, None, notes=f'Revision: {item.message[:200]}')
    ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.FIXED)
    return {**job.checkpoint, 'new_version': new.number, 'pages': sorted(changes)}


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
        raise CimError(f'The financial pages ({", ".join(f"page {n}" for n in stale)}) do not match the approved financial '
                       'review. Save the pages again to rebuild their figures.', status=409)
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
    fields = ('key', 'title', 'section', 'layout', 'body', 'blocks', 'points', 'snapshot', 'sources_note')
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
    if review is not None and review.status in (Job.Status.BLOCKED, Job.Status.FAILED):
        job = review
    if job is None or job.status not in (Job.Status.BLOCKED, Job.Status.FAILED):
        raise CimError('The latest version is not blocked or failed; nothing to retry', status=409)
    if cim.status not in (CimVersion.Status.QA,):
        raise CimError(f'Version {cim.number} is {cim.status}; only a version waiting for its PDF can be re-rendered', status=409)
    job.status, job.error = Job.Status.QUEUED, None
    job.max_attempts = max(job.max_attempts, job.attempts + 1)
    job.save(update_fields=['status', 'error', 'max_attempts', 'updated_at'])
    enqueue(job)
    job.refresh_from_db()
    return cim, job
