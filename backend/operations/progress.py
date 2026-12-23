"""PORT-06: a deal's work in progress, from the jobs' own checkpoints (D62). Each item names the work, its current
stage and, for failed or blocked work, the reason in plain words. No percentages and no invented success: a job is
"done" only when it finished, and running work shows only the stage its checkpoint reports."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Job

RECENT = timedelta(hours=2)      # finished work shown as "done"
ATTENTION = timedelta(days=2)    # failed or blocked work shown until handled (or older than this)

LABELS = {
    'interview_ai': 'Interview AI suggestions', 'interview_tailoring': 'Tailoring the interview',
    'interview_review': 'Interview review', 'interview_edit': 'Editing the interview with AI',
    'cim_write': 'Writing the CIM', 'cim_autodraft': 'Drafting the CIM', 'cim_render': 'Rendering the CIM',
    'cim_editor_review': 'Principal Editor review', 'cim_editor_fix': 'Principal Editor corrections',
    'cim_image_review': 'Checking CIM page images', 'cim_revision': 'Revising the CIM',
    'listing_write': 'Writing listing copy', 'listing_edit': 'Editing listing copy', 'qa_draft': 'Drafting buyer Q&A',
    'deliver_email': 'Sending an email', 'unsplash_download': 'Saving a stock photo',
    'voice_transcribe': 'Transcribing a voice note',
}
STEPS = {
    'queued': 'Waiting to start', 'outline': 'Planning the pages', 'saving': 'Saving', 'reading': 'Reading the sources',
    'marketplace': 'Writing the marketplace description', 'overview': 'Writing the company overview',
    'checking': 'Checking the layout', 'research': 'Reading the company website', 'tailoring': 'Tailoring questions',
    'checks': 'Running checks', 'rendering': 'Rendering PowerPoint and PDF',
}
COUNTED = {'writing': 'Writing page', 'reviewing': 'Reviewing text, part', 'images': 'Checking page images, part',
           'prefill': 'Suggesting answers, part', 'ai_review': 'Reviewing answers, part'}
STATE = {Job.Status.QUEUED: 'queued', Job.Status.RUNNING: 'running', Job.Status.SUCCEEDED: 'done',
         Job.Status.FAILED: 'failed', Job.Status.BLOCKED: 'blocked'}


def stage(job):
    """The current stage in words, from the checkpoint the job itself keeps."""
    cp = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    if job.status == Job.Status.QUEUED and job.attempts and job.error:  # failed once; its retry is due (D96)
        return f'Trying again after a problem: {blocker(job)}'
    step = cp.get('step') or ('queued' if job.status == Job.Status.QUEUED else '')
    if step in COUNTED and cp.get('total'):
        at = min(int(cp.get('done') or 0) + 1, int(cp['total']))
        text = f"{COUNTED[step]} {at} of {cp['total']}"
        if step == 'writing' and cp.get('page'):
            text += f": {cp['page']}"
    elif step == 'correcting':
        text = f"Correcting {len(cp.get('pages') or [])} page(s)"
    elif step in STEPS:
        text = STEPS[step]
    elif job.kind == 'cim_render' and job.status == Job.Status.RUNNING:
        text = STEPS['rendering']
    else:
        text = 'Working' if job.status == Job.Status.RUNNING else ''
    if cp.get('round') and job.kind in ('cim_editor_review', 'cim_editor_fix', 'cim_image_review'):
        text = f"{text} · round {cp['round']}" if text else f"Round {cp['round']}"
    return text


def blocker(job):
    """The first line of the recorded error, without the exception's class name."""
    first = (job.error or '').strip().splitlines()[0] if (job.error or '').strip() else ''
    if ': ' in first and first.split(': ', 1)[0].replace('.', '').isidentifier():
        first = first.split(': ', 1)[1]
    return first[:300] or 'The work stopped; open the step to try again.'


def item(job, now=None):
    from dealhack.tasks import waiting_too_long

    lost = waiting_too_long(job, now)  # queued, and nobody picked it up: shown as failed with its last error (D96)
    seconds = None
    if job.started_at:
        seconds = int(((job.finished_at or timezone.now()) - job.started_at).total_seconds())
    data = {'_id': str(job.id), 'kind': job.kind, 'label': LABELS.get(job.kind, job.kind.replace('_', ' ').capitalize()),
            'state': 'failed' if lost else STATE.get(job.status, job.status),
            'stage': stage(job) if job.status in (Job.Status.QUEUED, Job.Status.RUNNING) and not lost else '',
            'startedAt': job.started_at.isoformat() if job.started_at else None,
            'finishedAt': job.finished_at.isoformat() if job.finished_at else None, 'seconds': seconds}
    if lost:
        data['blocker'] = blocker(job) if job.error else 'It did not start (the server restarted); open the step to try again.'
    elif job.status in (Job.Status.FAILED, Job.Status.BLOCKED):
        data['blocker'] = blocker(job)
    return data


def deal_progress(deal, now=None):
    now = now or timezone.now()
    jobs = Job.objects.filter(deal=deal)
    from dealhack.tasks import LOST_AFTER

    lost = Q(status=Job.Status.QUEUED, updated_at__lt=now - LOST_AFTER)  # nobody picked it up (D96): needs attention
    active = jobs.filter(status__in=[Job.Status.QUEUED, Job.Status.RUNNING]).exclude(lost).order_by('created_at')
    attention = jobs.filter((Q(status__in=[Job.Status.FAILED, Job.Status.BLOCKED]) | lost),
                            updated_at__gte=now - ATTENTION).order_by('-updated_at')
    recent = jobs.filter(status=Job.Status.SUCCEEDED, finished_at__gte=now - RECENT).order_by('-finished_at')[:10]
    return {'busy': active.exists(), 'active': [item(j, now) for j in active[:20]], 'attention': [item(j, now) for j in attention[:10]],
            'recent': [item(j) for j in recent], 'checkedAt': now.isoformat()}
