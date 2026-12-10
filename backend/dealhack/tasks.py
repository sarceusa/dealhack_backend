"""Durable job lifecycle. Each job kind has a registered handler; a kind without one fails CLOSED (blocked)."""
import threading
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from operations.models import Job

# A running job whose worker has not finished within this time is treated as stalled.
STALE_AFTER = timedelta(minutes=15)
HANDLERS = {}
# Kinds too slow to run inside a web request (seconds to minutes: rendering, AI calls that wait out rate limits).
SLOW_KINDS = {'cim_render', 'interview_ai', 'interview_tailoring'}


class JobBlocked(Exception):
    """Raise from a handler when an external prerequisite is missing; the job stops without retry."""


class JobFailed(Exception):
    """Raise from a handler for a permanent failure; the job stops without retry."""


def handler(kind):
    def register(func):
        HANDLERS[kind] = func
        return func
    return register


def enqueue(job):
    """Run now (JOBS_INLINE) or hand to Celery after the surrounding transaction commits."""
    if settings.JOBS_INLINE:
        if job.kind in SLOW_KINDS and getattr(settings, 'JOBS_INLINE_BACKGROUND', False):
            transaction.on_commit(lambda: _start_thread(str(job.id)))
            return 'background'
        from operations.ai import quick_calls

        with quick_calls():  # inside the web request: AI calls never wait out a rate limit (the server would time out)
            return run_job.run(str(job.id))
    transaction.on_commit(lambda: run_job.delay(str(job.id)))
    return 'queued'


def _start_thread(job_id):
    def work():
        from django.db import connection
        try:
            run_job.run(job_id)
        finally:
            connection.close()
    threading.Thread(target=work, name=f'job-{job_id}', daemon=True).start()


@shared_task(name='dealhack.dispatch_jobs')
def dispatch_jobs():
    # Celery beat re-enqueues committed jobs; the idempotency key is unique in PostgreSQL.
    stale_before = timezone.now() - STALE_AFTER
    ids = list(Job.objects.filter(status=Job.Status.QUEUED).values_list('id', flat=True)[:50])
    ids += list(Job.objects.filter(status=Job.Status.RUNNING, started_at__lt=stale_before).values_list('id', flat=True)[:50])
    for job_id in set(ids):
        run_job.delay(str(job_id))
    return len(ids)


def _finish(job_id, status, error=None, checkpoint=None):
    with transaction.atomic():
        job = Job.objects.select_for_update().get(id=job_id)
        job.status = status
        job.error = error
        if checkpoint is not None:
            job.checkpoint = checkpoint
        job.finished_at = timezone.now() if status != Job.Status.QUEUED else None
        job.save(update_fields=['status', 'error', 'checkpoint', 'finished_at', 'updated_at'])
    return status


@shared_task(name='dealhack.run_job', bind=True, acks_late=True, max_retries=3)
def run_job(self, job_id):
    now = timezone.now()
    with transaction.atomic():
        job = Job.objects.select_for_update().get(id=job_id)
        if job.status in (Job.Status.SUCCEEDED, Job.Status.BLOCKED, Job.Status.FAILED):
            return job.status
        if job.status == Job.Status.RUNNING and job.started_at and job.started_at > now - STALE_AFTER:
            return 'already running'
        if job.attempts >= job.max_attempts:
            job.status = Job.Status.FAILED
            job.error = 'Retry limit reached'
            job.finished_at = now
            job.save(update_fields=['status', 'error', 'finished_at', 'updated_at'])
            return job.status
        job.status = Job.Status.RUNNING
        job.attempts += 1
        job.started_at = now
        job.save(update_fields=['status', 'attempts', 'started_at', 'updated_at'])

    func = HANDLERS.get(job.kind)
    if func is None:
        # No adapter for this kind yet. Fail CLOSED and make the missing integration visible.
        return _finish(job_id, Job.Status.BLOCKED, 'Integration not configured. Requires a verified adapter for this job kind.',
                       {**job.checkpoint, 'blocked_at': 'provider_adapter'})
    try:
        checkpoint = func(job) or job.checkpoint
    except JobBlocked as exc:
        return _finish(job_id, Job.Status.BLOCKED, str(exc), {**job.checkpoint, 'blocked_at': job.kind})
    except JobFailed as exc:
        return _finish(job_id, Job.Status.FAILED, str(exc))
    except Exception as exc:  # unexpected: retry later (dispatch_jobs) until max_attempts
        status = Job.Status.QUEUED if job.attempts < job.max_attempts else Job.Status.FAILED
        return _finish(job_id, status, f'{type(exc).__name__}: {exc}'[:2000])
    return _finish(job_id, Job.Status.SUCCEEDED, None, checkpoint)


def register_handlers():
    """Import modules that register handlers (called from AppConfig.ready)."""
    from collateral import cim  # noqa: F401
    from interviews import prefill, tailoring  # noqa: F401
    from operations import email  # noqa: F401
