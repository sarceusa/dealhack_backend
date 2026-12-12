"""Run the periodic work once: the 24-hour listing reminders and the jobs whose runner was lost.

Production has no Celery beat (JOBS_INLINE): the Dockerfile runs this every SCHEDULER_INTERVAL seconds while
RUN_SCHEDULER=1. With a Celery worker and beat, set RUN_SCHEDULER=0 (beat runs dispatch_jobs and the reminders).
"""
from django.core.management.base import BaseCommand

from dealhack.tasks import run_due


class Command(BaseCommand):
    help = 'Send due listing reminders and run again the jobs whose runner was lost (once).'

    def handle(self, *args, **options):
        result = run_due()
        reminders, jobs = result['reminders'], result['jobs']
        self.stdout.write(f'Scheduled run: {reminders} reminder{"s" if reminders != 1 else ""} sent, '
                          f'{jobs} job{"s" if jobs != 1 else ""} run again.')
        for error in result['errors']:
            self.stderr.write(error)
