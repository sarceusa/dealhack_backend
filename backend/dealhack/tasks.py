"""Durable job lifecycle. Each job kind has a registered handler; a kind without one fails CLOSED (blocked)."""
import logging
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from operations.models import Job

log = logging.getLogger(__name__)

# A running job without a sign of life (Job.updated_at: operations.ai._alive, progress saves) for this long is stalled.
STALE_AFTER = timedelta(minutes=15)
# Every job is enqueued as it is created, so one still queued after this long lost its thread (e.g. a restart).
QUEUED_AFTER = timedelta(minutes=2)
# A job that failed for a passing reason (Job back to QUEUED) is tried again in its own thread after this pause (D96),
# so a server without Celery or the scheduler (the dev server) does not leave it waiting for a retry that never comes.
RETRY_DELAY = timedelta(minutes=1)
# A job still queued this long was not picked up (its thread or the scheduler was lost): it is shown as failed, with
# its last error, and Retry production (or the step's retry) runs it again. Longer than the scheduler's interval.
LOST_AFTER = timedelta(minutes=10)
# Jobs run again per scheduled run (they run one after another; the next run picks up the rest).
RECOVER_LIMIT = 10
HANDLERS = {}
# Kinds too slow to run inside a web request (seconds to minutes: rendering, AI calls that wait out rate limits).
SLOW_KINDS = {'research_market', 'cim_render', 'interview_ai', 'interview_tailoring', 'cim_write', 'cim_autodraft', 'cim_editor_review',
              'listing_write', 'interview_review',
              'unsplash_download', 'voice_transcribe'}  # never holds up "Use this photo" while Unsplash answers (D52)


class JobBlocked(Exception):
    """Raise from a handler when an external prerequisite is missing; the job stops without retry."""


class JobFailed(Exception):
    """Raise from a handler for a permanent failure; the job stops without retry."""


def handler(kind):
    def register(func):
        HANDLERS[kind] = func
        return func
    return register


_local = threading.local()


@contextmanager
def in_foreground():
    """Jobs enqueued inside run here and now (the scheduler process: a background thread would die with it)."""
    before = getattr(_local, 'foreground', False)
    _local.foreground = True
    try:
        yield
    finally:
        _local.foreground = before


def enqueue(job):
    """Run now (JOBS_INLINE) or hand to Celery after the surrounding transaction commits."""
    if settings.JOBS_INLINE:
        if getattr(_local, 'foreground', False):
            return run_job.run(str(job.id))
        if job.kind in SLOW_KINDS and getattr(settings, 'JOBS_INLINE_BACKGROUND', False):
            transaction.on_commit(lambda: _start_thread(str(job.id)))
            return 'background'
        from operations.ai import quick_calls

        with quick_calls():  # inside the web request: AI calls never wait out a rate limit (the server would time out)
            status = run_job.run(str(job.id))
        if status == Job.Status.QUEUED and getattr(settings, 'JOBS_INLINE_BACKGROUND', False):
            _start_thread(str(job.id), retry=True)  # failed for a passing reason: tried again after RETRY_DELAY
        return status
    transaction.on_commit(lambda: run_job.delay(str(job.id)))
    return 'queued'


def run_with_retries(job_id, wait=time.sleep):
    """Run the job; while it fails for a passing reason (run_job puts it back to QUEUED), wait RETRY_DELAY and run it
    again. run_job stops it at its attempt limit (FAILED), so this ends."""
    status = run_job.run(job_id)
    while status == Job.Status.QUEUED:
        wait(RETRY_DELAY.total_seconds())
        status = run_job.run(job_id)
    return status


def _start_thread(job_id, retry=False):
    def work():
        from django.db import connection
        try:
            if retry:
                time.sleep(RETRY_DELAY.total_seconds())
            run_with_retries(job_id)
        finally:
            connection.close()
    threading.Thread(target=work, name=f'job-{job_id}', daemon=True).start()


def waiting_too_long(job, now=None):
    """A queued job nobody picked up for LOST_AFTER (D96): shown as failed with its last error, so it can be retried."""
    return job.status == Job.Status.QUEUED and job.updated_at < (now or timezone.now()) - LOST_AFTER


def stalled_jobs(now):
    return Job.objects.filter(status=Job.Status.RUNNING, updated_at__lt=now - STALE_AFTER)


@shared_task(name='dealhack.dispatch_jobs')
def dispatch_jobs():
    # Celery beat re-enqueues committed jobs; the idempotency key is unique in PostgreSQL.
    ids = list(Job.objects.filter(status=Job.Status.QUEUED).values_list('id', flat=True)[:50])
    ids += list(stalled_jobs(timezone.now()).values_list('id', flat=True)[:50])
    for job_id in set(ids):
        run_job.delay(str(job_id))
    return len(ids)


def run_due(now=None, limit=RECOVER_LIMIT):
    """The periodic work, once, for a deployment without a Celery worker and beat (JOBS_INLINE; manage.py
    run_scheduled, started by the Dockerfile): the 24-hour listing reminders, then the jobs whose runner was lost
    (queued and untouched for QUEUED_AFTER, or running without a sign of life for STALE_AFTER), run here.
    One part failing does not stop the other; errors are returned and logged."""
    from collateral.listings import remind_stale

    now = now or timezone.now()
    result = {'reminders': 0, 'jobs': 0, 'calls': 0, 'errors': []}
    try:
        result['reminders'] = remind_stale(now)
    except Exception as exc:  # noqa: BLE001 - logged and reported; the job recovery still runs
        log.exception('Scheduled listing reminders failed')
        result['errors'].append(f'reminders: {type(exc).__name__}: {exc}')
    try:  # brokers' Fathom calls (deals.fathom): a Fathom problem never stops the rest
        from deals.fathom import sync_due

        with in_foreground():  # an automatic deal folder's interview job runs in this process, not a dying thread
            result['calls'], errors = sync_due(now)
        result['errors'] += errors
    except Exception as exc:  # noqa: BLE001 - logged and reported; the job recovery still runs
        log.exception('Scheduled Fathom sync failed')
        result['errors'].append(f'fathom: {type(exc).__name__}: {exc}')
    if getattr(settings, 'QA_AGENT_ENABLED', False):
        try:  # OPS-03/04/06: daily QA checks, incidents, the developer agent's proposals, post-deploy verification
            from operations.qa_agent import scheduled

            scheduled(now)
        except Exception as exc:  # noqa: BLE001 - logged and reported; the job recovery still runs
            log.exception('Scheduled QA agent failed')
            result['errors'].append(f'qa: {type(exc).__name__}: {exc}')
    lost = Job.objects.filter(status=Job.Status.QUEUED, updated_at__lt=now - QUEUED_AFTER).order_by('updated_at')
    ids = list(lost.values_list('id', flat=True)[:limit])
    ids += list(stalled_jobs(now).order_by('updated_at').values_list('id', flat=True)[:limit - len(ids)])
    for job_id in ids:
        try:
            run_job.run(str(job_id))
            result['jobs'] += 1
        except Exception as exc:  # noqa: BLE001 - run_job records handler errors itself; this is the lock or the DB
            log.exception('Scheduled run of job %s failed', job_id)
            result['errors'].append(f'job {job_id}: {type(exc).__name__}: {exc}')
    return result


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
        # A long job (AI runs wait out rate limits) is alive while it keeps touching updated_at, whenever it started.
        if job.status == Job.Status.RUNNING and job.updated_at > now - STALE_AFTER:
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
    from collateral import cim, editor, listing_writer, stock, writer  # noqa: F401
    from interviews import editorial, prefill, tailoring  # noqa: F401
    from operations import email, voice  # noqa: F401
