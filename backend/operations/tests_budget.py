"""COST-07/COST-08/OWN-04: AI spend by agent and workflow, and budget alerts. Crossing a deal's soft limit, or being
stopped by its hard limit, records one audit event (in-app notices for the broker, the brand's admins and the owners)
and queues one email to the brand's alert addresses, once per limit; raising the limit re-arms the alert."""
from decimal import Decimal

from django.test import TestCase

from accounts.models import Membership, Organization, User
from deals.models import Deal
from operations.ai import AiBlocked, agent_label, ai_complete, soft_limit, workflow_for
from operations.models import AiModel, AuditEvent, EmailMessage, Notification

SOFT, HARD = 'ai.budget_soft_exceeded', 'ai.budget_hard_reached'


class LabelsTest(TestCase):
    def test_workflow_from_the_task_type(self):
        self.assertEqual(workflow_for('interview_prefill'), 'Seller Interview')
        self.assertEqual(workflow_for('cim_editor_review'), 'CIM')
        self.assertEqual(workflow_for('listing_write'), 'Listing content')
        self.assertEqual(workflow_for('qa_draft'), 'Buyer Q&A')
        self.assertEqual(workflow_for('research_industry'), 'Research')
        self.assertEqual(workflow_for('financial_extract'), 'Financials')
        self.assertEqual(workflow_for('summary'), 'Other')

    def test_agent_names_are_joined_and_readable(self):
        self.assertEqual(agent_label('interview-editor'), agent_label('interview_editor'))
        self.assertEqual(agent_label('qa_writer'), 'Buyer Q&A writer')
        self.assertEqual(agent_label('something_new'), 'Something new')


class BudgetAlertTest(TestCase):
    def setUp(self):
        self.org = Organization.objects.get(slug='website-closers')
        self.org.budget_rules = {'alertEmails': ['finance@example.com']}
        self.org.save()
        self.broker = User.objects.create_user('b@x.test', password='long_random_password_1', full_name='B')
        admin = User.objects.create_user('a@x.test', password='long_random_password_1', full_name='A')
        Membership.objects.create(user=admin, organization=self.org, role='admin', is_active=True)
        User.objects.create_user('o@x.test', password='long_random_password_1', full_name='O', is_owner=True)
        self.deal = Deal.objects.create(organization=self.org, broker=self.broker, code='WC-1', company_name='Acme',
                                        owner_name='O', owner_email='o@x.test', industry='SaaS', description='d')
        # ten cents per token, so each call costs well over the limits below
        AiModel.objects.filter(provider='mock').update(input_usd_per_mtok=Decimal('100000'),
                                                       output_usd_per_mtok=Decimal('100000'))

    def call(self, text='hello world', **kwargs):
        return ai_complete('summary', text, deal=self.deal, use_cache=False, **kwargs)

    def alerts(self, action):
        return AuditEvent.objects.filter(deal=self.deal, action=action)

    def test_soft_limit_falls_back_to_the_brand_default(self):
        self.assertIsNone(soft_limit(self.deal))
        self.org.budget_rules = {**self.org.budget_rules, 'dealSoftUsd': 7}
        self.org.save()
        self.deal.refresh_from_db()
        self.assertEqual(soft_limit(self.deal), Decimal('7'))
        self.deal.ai_soft_limit_usd = Decimal('3')
        self.assertEqual(soft_limit(self.deal), Decimal('3'))

    def test_crossing_the_soft_limit_alerts_once(self):
        self.deal.ai_soft_limit_usd = Decimal('0.10')
        self.deal.save()
        self.call()
        self.assertEqual(self.alerts(SOFT).count(), 1)
        told = set(Notification.objects.filter(event__action=SOFT).values_list('user__email', flat=True))
        self.assertEqual(told, {'b@x.test', 'a@x.test', 'o@x.test'})
        mail = EmailMessage.objects.get(kind='budget_alert')
        self.assertEqual(mail.recipients, ['finance@example.com'])
        self.assertIn('WC-1', mail.subject)
        self.call('a second request')
        self.assertEqual(self.alerts(SOFT).count(), 1)
        self.assertEqual(EmailMessage.objects.filter(kind='budget_alert').count(), 1)

    def test_a_higher_limit_re_arms_the_alert(self):
        self.deal.ai_soft_limit_usd = Decimal('0.10')
        self.deal.save()
        self.call()
        spent = sum(c.cost_usd for c in self.deal.ai_calls.all())
        self.deal.ai_soft_limit_usd = spent + Decimal('0.05')
        self.deal.save()
        self.call('another request')
        self.assertEqual(self.alerts(SOFT).count(), 2)
        self.assertEqual(EmailMessage.objects.filter(kind='budget_alert').count(), 2)

    def test_development_calls_do_not_alert(self):
        self.deal.ai_soft_limit_usd = Decimal('0.10')
        self.deal.save()
        self.call(is_development=True)
        self.assertFalse(self.alerts(SOFT).exists())

    def test_the_hard_limit_block_alerts_once(self):
        self.deal.ai_hard_limit_usd = Decimal('0.10')
        self.deal.save()
        for _ in range(2):
            with self.assertRaisesMessage(AiBlocked, 'budget'):
                self.call()
        self.assertEqual(self.alerts(HARD).count(), 1)
        self.assertEqual(EmailMessage.objects.filter(kind='budget_alert').count(), 1)
        self.assertTrue(Notification.objects.filter(event__action=HARD, user=self.broker).exists())

    def test_no_alert_addresses_means_in_app_notices_only(self):
        self.org.budget_rules = {}
        self.org.save()
        self.deal.refresh_from_db()
        self.deal.ai_soft_limit_usd = Decimal('0.10')
        self.deal.save()
        self.call()
        self.assertEqual(self.alerts(SOFT).count(), 1)
        self.assertFalse(EmailMessage.objects.filter(kind='budget_alert').exists())
