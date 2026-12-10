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

from .models import CimVersion, ReviewItem
from .pptx_builder import DEFAULT_DESIGN, DESIGNS, build_pptx, layout_findings
from .render import RenderUnavailable, pdf_to_pngs, pptx_to_pdf

TEMPLATE_KEY = DEFAULT_DESIGN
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


def design_of(cim):
    return cim.template_key if cim and cim.template_key in DESIGNS else DEFAULT_DESIGN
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
    if not isinstance(raw, list) or not raw:
        raise CimError('pages must be a non-empty list')
    pages = []
    for page in raw:
        if not isinstance(page, dict):
            raise CimError('Each page must be an object')
        title = str(page.get('title') or '').strip()[:200]
        body = str(page.get('body') or '').strip()[:20000]
        if title or body:
            pages.append({'title': title, 'body': body})
    if not pages:
        raise CimError('Add at least one page with a title or body')
    return pages


@transaction.atomic
def save_pages(deal, pages, user, notes='', design=None):
    """Create the next version from page text and build its PowerPoint. Rendering runs as a job.

    Production is deduplicated by input hash: saving the same pages, design and inputs again while the
    latest version is still in production or ready returns that version instead of rendering again.
    """
    if pages is None and latest(deal) is not None:
        pages = [{'title': p.get('title', ''), 'body': p.get('body', '')} for p in latest(deal).pages]
    pages = clean_pages(pages)
    if design is not None and design not in DESIGNS:
        raise CimError(f'design must be one of: {", ".join(DESIGNS)}')
    review = current_review(deal)
    interview = deal.interviews.order_by('-created_at').first()
    interview_version = interview.versions.order_by('-number').first() if interview else None
    if review is None or interview_version is None:
        raise CimError('Enter the financials (and keep the interview) before saving CIM pages', status=409)
    previous = deal.cim_versions.select_for_update().order_by('-number')
    last = previous.first()
    design = design or design_of(last)
    from . import images as cim_images

    source = json.dumps({'pages': pages, 'review': str(review.id), 'interview': str(interview_version.id),
                         'design': design, 'images': cim_images.signature(deal)}, sort_keys=True)
    source_hash = hashlib.sha256(source.encode()).hexdigest()
    if last and last.source_hash == source_hash and last.status in (CimVersion.Status.QA, CimVersion.Status.READY,
                                                                    CimVersion.Status.GENERATING):
        return last
    previous.filter(status__in=OPEN_STATES).update(status=CimVersion.Status.SUPERSEDED)
    cim = CimVersion.objects.create(
        deal=deal, number=(last.number + 1) if last else 1, status=CimVersion.Status.GENERATING,
        financial_review=review, interview_version=interview_version, template_key=design,
        source_hash=source_hash, pages=pages, images=[list(i) for i in cim_images.signature(deal)],
    )
    pictures, picture_problems = cim_images.prepare(deal, len(pages))
    pptx, plan = build_pptx(deal, pages, design, pictures)
    cim.pptx_file = store_bytes(deal, pptx, f'{deal.code}_CIM_v{cim.number}.pptx', 'cim_pptx', PPTX_MIME, user)
    for page, message in layout_findings(plan) + picture_problems:
        ReviewItem.objects.create(deal=deal, cim=cim, page_number=page, kind=ReviewItem.Kind.FINDING,
                                  check_type=ReviewItem.CheckType.VISUAL, severity=ReviewItem.Severity.MAJOR,
                                  message=message, created_by=None)
    cim.status = CimVersion.Status.QA
    cim.save()
    if deal.stage in ('intake', 'interview'):
        deal.stage = 'cim'
        deal.save(update_fields=['stage', 'updated_at'])
    job, _ = create_job(kind='cim_render', idempotency_key=f'cim-render:{cim.id}', deal=deal)
    job.checkpoint = {'cim_id': str(cim.id), 'notes': notes[:500]}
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
        # Slide 1 is the cover; content page i is slide i+1.
        for index, page in enumerate(pages, start=1):
            if index < len(images):
                image = store_bytes(deal, images[index], f'{deal.code}_CIM_v{cim.number}_p{index}.png', 'cim_page', 'image/png')
                page['render_file_id'] = str(image.id)
        if len(images) != len(pages) + 1:
            ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.FINDING, check_type=ReviewItem.CheckType.VISUAL,
                                      severity=ReviewItem.Severity.CRITICAL,
                                      message=f'Rendered {len(images)} slides; expected {len(pages) + 1}.')
        cim.pages = pages
        cim.status = CimVersion.Status.READY
        cim.save()
    return {**job.checkpoint, 'pdf': str(cim.pdf_file_id), 'images': len(images)}


def render_state(cim):
    from operations.models import Job

    job = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first()
    if job is None:
        return {'status': 'none', 'error': '', 'attempts': 0, 'escalated': False}
    # Retries are capped (Job.max_attempts, 3 by default); a failed or blocked job after that is escalated.
    escalated = job.status in ('failed', 'blocked') and job.attempts >= min(job.max_attempts or 3, 3)
    return {'status': job.status, 'error': job.error or '', 'attempts': job.attempts, 'escalated': escalated}


# ---- revisions ---------------------------------------------------------------------------------

def _target_page(instruction, count):
    match = re.search(r'\bpage\s*(\d+)', instruction, re.I)
    if match and 1 <= int(match.group(1)) <= count:
        return int(match.group(1))
    return None


def validate_revision(text):
    try:
        data = json.loads(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, dict) or not isinstance(data.get('page'), int) or not isinstance(data.get('body'), str):
        return 'expected {"page": int, "body": str}'
    return None


@transaction.atomic
def request_revision(deal, instruction, user, category=None):
    instruction = (instruction or '').strip()
    if len(instruction) < 5:
        raise CimError('Describe the change in a few words')
    if category and category not in CATEGORY_NAMES:
        raise CimError(f'category must be one of: {", ".join(CATEGORY_NAMES)}')
    category = category or classify_correction(instruction)
    cim = latest(deal)
    if cim is None:
        raise CimError('Save CIM pages before requesting revisions', status=409)
    item = ReviewItem.objects.create(deal=deal, cim=cim, kind=ReviewItem.Kind.REVISION, message=instruction[:4000],
                                     page_number=_target_page(instruction, len(cim.pages)), created_by=user,
                                     category=category)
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


@handler('cim_revision')
def revise(job):
    """Targeted change: only the page the instruction refers to is rewritten (OM-08)."""
    item = ReviewItem.objects.select_related('cim', 'deal').get(id=job.checkpoint['review_item_id'])
    if item.status != ReviewItem.Status.OPEN:
        return {**job.checkpoint, 'skipped': item.status}
    cim, deal = item.cim, item.deal
    pages = [dict(p) for p in cim.pages]
    target = item.page_number or len(pages)
    prompt = 'Revise one CIM page. Return JSON {"page": n, "body": "..."} only.\n' + json.dumps(
        {'instruction': item.message, 'page': target, 'title': pages[target - 1]['title'], 'body': pages[target - 1]['body']})
    try:
        text = ai_complete('cim_revision', prompt, deal=deal, job=job, agent='editor', confidential=True,
                           validate=validate_revision)
        result = json.loads(text)
        if not 1 <= result['page'] <= len(pages):
            raise AiBlocked('the revision referred to a page that does not exist')
    except AiBlocked as exc:  # not applied: shown as such, and the broker can send the request again
        ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.REJECTED)
        raise JobBlocked(str(exc))
    pages[result['page'] - 1]['body'] = result['body']
    new = save_pages(deal, [{'title': p['title'], 'body': p['body']} for p in pages], None,
                     notes=f'Revision: {item.message[:200]}', design=design_of(cim))
    ReviewItem.objects.filter(id=item.id).update(status=ReviewItem.Status.FIXED)
    return {**job.checkpoint, 'new_version': new.number}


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


@handler('cim_autodraft')
def autodraft(job):
    from .composition import compose

    deal = job.deal
    if deal.cim_versions.exists():
        return {**job.checkpoint, 'skipped': 'a CIM version already exists'}
    plan = compose(deal)
    cim = save_pages(deal, [{'title': p['title'], 'body': p['body']} for p in plan['pages']], None,
                     'Automatic first draft from the rule-based composition')
    return {**job.checkpoint, 'cim': str(cim.id), 'pages': len(plan['pages'])}


def retry_render(deal):
    """Run a blocked or failed render of the latest version again (e.g. after LibreOffice was installed)."""
    from operations.models import Job

    cim = latest(deal)
    if cim is None:
        raise CimError('There is no CIM version to render', status=404)
    job = Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').first()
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
