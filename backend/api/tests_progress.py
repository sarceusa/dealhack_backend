"""PORT-06: real job progress for a deal. Stages come from the jobs' own checkpoints; blockers in plain words;
never a percentage or an invented success."""
import json
from datetime import timedelta

from django.utils import timezone

from operations.models import Job

from .testing import ApiTestBase


class ProgressTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')
        old = timezone.now() - timedelta(days=10)  # the deal's own set-up jobs: long finished
        Job.objects.filter(deal_id=self.deal['_id']).update(status='succeeded', created_at=old, updated_at=old, finished_at=old)

    def job(self, kind, status, checkpoint=None, error=None, age=timedelta(0), key=None):
        job = Job.objects.create(deal_id=self.deal['_id'], kind=kind, status=status, checkpoint=checkpoint or {},
                                 error=error, idempotency_key=key or f'{kind}-{status}-{Job.objects.count()}',
                                 started_at=timezone.now() - age - timedelta(seconds=30))
        Job.objects.filter(id=job.id).update(updated_at=timezone.now() - age, created_at=timezone.now() - age)
        if status in ('succeeded', 'failed', 'blocked'):
            Job.objects.filter(id=job.id).update(finished_at=timezone.now() - age)
        return job

    def progress(self):
        response = self.client.get(f"/api/deals/{self.deal['_id']}/progress")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_running_work_shows_its_real_stage(self):
        self.job('cim_write', 'running', {'step': 'writing', 'done': 2, 'total': 16, 'page': 'Customers & Market'})
        self.job('cim_editor_review', 'queued', {'step': 'queued', 'round': 1})
        data = self.progress()
        self.assertTrue(data['busy'])
        stages = {item['kind']: item for item in data['active']}
        self.assertEqual(stages['cim_write']['label'], 'Writing the CIM')
        self.assertEqual(stages['cim_write']['stage'], 'Writing page 3 of 16: Customers & Market')
        self.assertEqual(stages['cim_editor_review']['stage'], 'Waiting to start · round 1')
        self.assertNotIn('%', json.dumps(data))

    def test_a_failed_job_shows_a_plain_blocker_and_old_work_is_left_out(self):
        self.job('listing_write', 'failed', error='AiBlocked: Monthly AI budget reached for this brand.\nTraceback ...')
        self.job('cim_render', 'succeeded', age=timedelta(days=3))
        data = self.progress()
        self.assertFalse(data['busy'])
        self.assertEqual([i['kind'] for i in data['attention']], ['listing_write'])
        self.assertEqual(data['attention'][0]['blocker'], 'Monthly AI budget reached for this brand.')
        self.assertEqual(data['recent'], [])

    def test_finished_work_is_listed_as_done_not_running(self):
        self.job('cim_render', 'succeeded', {'step': 'done'}, age=timedelta(minutes=5))
        data = self.progress()
        self.assertEqual([(i['kind'], i['state']) for i in data['recent']], [('cim_render', 'done')])
        self.assertEqual(data['active'], [])

    def test_another_brand_cannot_see_the_progress(self):
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(f"/api/deals/{self.deal['_id']}/progress").status_code, 404)
