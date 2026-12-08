from decimal import Decimal

from django.test import TestCase, override_settings

from accounts.models import Organization, User
from deals.models import Deal
from operations.ai import AiBlocked, ai_complete
from operations.models import AiCacheEntry, AiCall, AiModel


@override_settings(AI_PROVIDERS_ENABLED=['mock'])
class AiRoutingTest(TestCase):
    def setUp(self):
        org = Organization.objects.get(slug='website-closers')
        broker = User.objects.create_user('b@x.test', password='long_random_password_1', full_name='B')
        self.deal = Deal.objects.create(organization=org, broker=broker, code='WC-1', company_name='Acme',
                                        owner_name='O', owner_email='o@x.test', industry='SaaS', description='d')
        self.mock = AiModel.objects.get(provider='mock')

    def test_ledger_and_cache(self):
        first = ai_complete('summary', 'hello world', deal=self.deal)
        second = ai_complete('summary', 'hello world', deal=self.deal)
        self.assertEqual(first, second)
        calls = list(AiCall.objects.order_by('created_at'))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].succeeded and calls[0].input_tokens > 0)
        self.assertIn('cache hit', calls[1].routing_reason)
        self.assertEqual(AiCacheEntry.objects.get().hits, 1)

    def test_confidential_never_routed_to_unapproved_model(self):
        AiModel.objects.update(is_active=False)
        AiModel.objects.create(provider='mock', name='free-trains-on-data', tier='free', allows_confidential=False,
                               benchmarks={'*': 1.0})
        with self.assertRaises(AiBlocked):
            ai_complete('summary', 'secret seller data', deal=self.deal, confidential=True)
        self.assertTrue(ai_complete('summary', 'public text', confidential=False))

    def test_escalates_after_validation_failure(self):
        AiModel.objects.create(provider='mock', name='premium-mock', tier='premium', allows_confidential=True,
                               benchmarks={'*': 1.0}, input_usd_per_mtok=Decimal('3'), output_usd_per_mtok=Decimal('15'))
        seen = []

        def validate(text):
            seen.append(text)
            return 'too short' if len(seen) == 1 else None

        ai_complete('summary', 'escalate me', deal=self.deal, validate=validate, use_cache=False)
        tiers = list(AiCall.objects.order_by('created_at').values_list('model__tier', 'succeeded'))
        self.assertEqual(tiers, [('local', False), ('premium', True)])
        self.assertGreater(AiCall.objects.get(succeeded=True).cost_usd, 0)

    def test_hard_budget_blocks(self):
        AiModel.objects.filter(id=self.mock.id).update(input_usd_per_mtok=Decimal('100000'))
        self.deal.ai_hard_limit_usd = Decimal('1')
        self.deal.save()
        with self.assertRaisesMessage(AiBlocked, 'budget'):
            ai_complete('summary', 'x' * 400, deal=self.deal, use_cache=False)

    def test_unbenchmarked_task_not_routed(self):
        AiModel.objects.filter(id=self.mock.id).update(benchmarks={'other_task': 0.9})
        with self.assertRaises(AiBlocked):
            ai_complete('summary', 'x', deal=self.deal, min_score=0.5)
