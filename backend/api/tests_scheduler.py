"""The periodic work production runs without a Celery beat: manage.py run_scheduled, started by the Dockerfile."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from dealhack.tasks import STALE_AFTER, run_due, run_job
from operations.models import EmailMessage, Job

from .tests_listings import GOOD, ListingTestBase


class ScheduledReminderTest(ListingTestBase):
    def test_sends_the_listing_reminder_once_it_is_due(self):
        self.approve_cim()
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)  # content is waiting
        self.assertEqual(run_due()['reminders'], 0)
        later = timezone.now() + timedelta(hours=25)
        self.assertEqual(run_due(later)['reminders'], 1)
        self.assertEqual(run_due(later)['reminders'], 0)
        self.assertEqual(EmailMessage.objects.filter(kind='listing_reminder').count(), 1)


class ScheduledJobTest(TestCase):
    def job(self, key, status, idle):
        """A job last touched `idle` ago; a running one started two hours ago."""
        started = timezone.now() - timedelta(hours=2) if status == Job.Status.RUNNING else None
        job = Job.objects.create(kind='slide_render', idempotency_key=key, status=status, started_at=started)
        Job.objects.filter(id=job.id).update(updated_at=timezone.now() - idle)
        return job

    def test_runs_again_the_jobs_whose_runner_was_lost(self):
        self.job('lost-queued', Job.Status.QUEUED, timedelta(minutes=5))  # its thread died with a restart
        self.job('lost-running', Job.Status.RUNNING, STALE_AFTER + timedelta(minutes=1))  # no sign of life
        self.job('just-queued', Job.Status.QUEUED, timedelta(seconds=10))  # its thread is about to start
        out = StringIO()
        call_command('run_scheduled', stdout=out)
        statuses = dict(Job.objects.values_list('idempotency_key', 'status'))
        # 'slide_render' has no handler, so a job that ran ends blocked.
        self.assertEqual(statuses, {'lost-queued': 'blocked', 'lost-running': 'blocked', 'just-queued': 'queued'})
        self.assertIn('2 jobs', out.getvalue())

    def test_a_long_job_with_a_recent_sign_of_life_is_not_run_twice(self):
        # Started two hours ago (a long AI run) but its heartbeat (updated_at) is a minute old: still working.
        busy = self.job('long-ai-run', Job.Status.RUNNING, timedelta(minutes=1))
        self.assertEqual(run_due()['jobs'], 0)
        self.assertEqual(run_job.run(str(busy.id)), 'already running')
        busy.refresh_from_db()
        self.assertEqual((busy.status, busy.attempts), ('running', 0))
