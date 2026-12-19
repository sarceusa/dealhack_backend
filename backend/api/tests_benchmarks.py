"""COST-04: model quality-cost benchmarks (owner console > Quality benchmarks). Each model's measured record over
the last 90 days (calls, failures, cost per call, tasks) next to the score the routing gate uses; the owner sets the
score, and the change is audited."""
from decimal import Decimal

from accounts.models import User
from operations.models import AiCall, AiModel, AuditEvent

from .testing import PASSWORD, ApiTestBase


class BenchmarkTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.model = AiModel.objects.create(provider='test', name='bench-model', tier='premium', allows_confidential=True,
                                            benchmarks={'*': 0.9})
        for ok, cost in ((True, '0.30'), (True, '0.10'), (False, '0.20')):
            AiCall.objects.create(model=self.model, agent='production', task_type='cim_write', cost_usd=Decimal(cost),
                                  succeeded=ok, routing_reason='test')

    def test_the_owner_sees_measured_outcomes_next_to_the_score(self):
        self.sign_in('owner@example.com')
        rows = {r['name']: r for r in self.client.get('/api/owner/benchmarks').json()['models']}
        row = rows['bench-model']
        self.assertEqual((row['score'], row['calls'], row['failureRate'], row['costPerCall']), (0.9, 3, 0.333, 0.2))
        self.assertEqual(row['tasks'][0]['task'], 'cim_write')

    def test_the_owner_sets_a_score_and_it_is_audited(self):
        self.sign_in('owner@example.com')
        response = self.send('patch', f'/api/owner/benchmarks/{self.model.id}', {'score': 0.95, 'note': 'Benchmark OM v2 passed'})
        self.assertEqual(response.status_code, 200, response.content)
        self.model.refresh_from_db()
        self.assertEqual(self.model.benchmarks['*'], 0.95)
        self.assertTrue(AuditEvent.objects.filter(action='benchmark.updated', object_id=str(self.model.id)).exists())
        self.assertEqual(self.send('patch', f'/api/owner/benchmarks/{self.model.id}', {'score': 1.5}).status_code, 400)

    def test_only_the_owner(self):
        self.sign_in('admin@example.com')
        self.assertEqual(self.client.get('/api/owner/benchmarks').status_code, 403)
