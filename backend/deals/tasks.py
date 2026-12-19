"""Celery tasks for deployments with a worker and beat (RUN_SCHEDULER=0); without them run_due does the same."""
from celery import shared_task


@shared_task(name='deals.fathom_sync')
def fathom_sync():
    from deals.fathom import sync_due

    imported, errors = sync_due()
    return {'calls': imported, 'errors': errors}
