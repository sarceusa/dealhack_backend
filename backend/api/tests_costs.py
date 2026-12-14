"""COST-07/COST-08: the owner console's AI spend by agent and by workflow. Charged totals leave out development calls,
which are shown on their own line (the same rule as a deal's spend against its budget)."""
from decimal import Decimal

from deals.models import Deal
from operations.models import AiCall, AiModel

from .tests_phase3 import DealTestBase


class CostBreakdownTest(DealTestBase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        User.objects.create_user('owner@example.com', password='Correct-horse-9', full_name='Olive Owner', is_owner=True)
        deal, model = Deal.objects.get(id=self.deal['_id']), AiModel.objects.get(provider='mock')
        AiCall.objects.all().delete()  # creating the deal already made calls; start from a known ledger
        for agent, task, cost, dev in [('qa_writer', 'qa_draft', '2', False), ('listing_writer', 'listing_write', '3', False),
                                       ('interview-editor', 'interview_edit', '1', False),
                                       ('interview_editor', 'interview_editor_review', '1', False),
                                       ('writer', 'cim_write', '5', True)]:
            AiCall.objects.create(deal=deal, organization=deal.organization, model=model, agent=agent, task_type=task,
                                  input_tokens=10, output_tokens=5, cost_usd=Decimal(cost), succeeded=True,
                                  is_development=dev, routing_reason='test')
        self.sign_out()
        response = self.client.post('/api/auth/login', {'email': 'owner@example.com', 'password': 'Correct-horse-9'},
                                    content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)

    def test_spend_by_agent_and_workflow(self):
        body = self.client.get('/api/owner/costs').json()
        self.assertEqual((body['totals']['cost'], body['totals']['calls']), (7.0, 4))
        self.assertEqual(body['development'], {'cost': 5.0, 'calls': 1})
        agents = {r['agent']: (r['cost'], r['calls']) for r in body['byAgent']}
        self.assertEqual(agents, {'Listing writer': (3.0, 1), 'Buyer Q&A writer': (2.0, 1), 'Interview editor': (2.0, 2)})
        workflows = {r['workflow']: (r['cost'], r['calls']) for r in body['byWorkflow']}
        self.assertEqual(workflows, {'Listing content': (3.0, 1), 'Buyer Q&A': (2.0, 1), 'Seller Interview': (2.0, 2)})
        self.assertEqual(body['byAgent'][0]['agent'], 'Listing writer')  # highest spend first
        self.assertEqual(sum(r['cost'] for r in body['byTask']), 7.0)
        self.assertEqual(sum(r['tokens'] for r in body['byAgent']), 60)
