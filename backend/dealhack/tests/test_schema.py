"""Database rules from the schema design, including the PostgreSQL triggers and views."""
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.models import Membership, Organization, User
from collateral.models import CimVersion, ListingVersion, ReviewItem, Slot
from dealhack.services.jobs import create_job
from dealhack.services.quality import enforce_publishable
from dealhack.tasks import run_job
from deals.models import Deal, FinancialLine, FinancialReview, ResearchItem, StoredFile
from interviews.models import Interview, InterviewVersion
from operations.models import AuditEvent, Job

class Fixtures(TestCase):
    def setUp(self):
        self.org = Organization.objects.get(slug='website-closers')
        self.broker = User.objects.create_user('broker@example.com', password='long_random_password_1', full_name='Broker')
        self.deal = Deal.objects.create(
            organization=self.org, broker=self.broker, code='WC-001', company_name='Acme', website='acme.test',
            owner_name='Owner', owner_email='owner@acme.test', industry='SaaS', description='A company',
        )
        self.review = FinancialReview.objects.create(deal=self.deal, version=1, status='approved')
        interview = Interview.objects.create(deal=self.deal)
        self.interview_version = InterviewVersion.objects.create(interview=interview, number=1, snapshot={})

    def cim(self, number, status='ready', **extra):
        return CimVersion.objects.create(
            deal=self.deal, number=number, status=status, financial_review=self.review,
            interview_version=self.interview_version, template_key='standard', source_hash='a' * 64, **extra,
        )

    def assertRejected(self, create):
        with self.assertRaises(IntegrityError), transaction.atomic():
            create()


class AccountsTest(Fixtures):
    def test_brands_seeded(self):
        self.assertEqual(set(Organization.objects.values_list('slug', flat=True)), {'website-closers', 'sellerforce', 'dealpipe'})

    def test_superuser_logs_in_by_email(self):
        user = User.objects.create_superuser('owner@example.com', password='long_random_password_2', full_name='Owner')
        self.assertTrue(user.is_superuser and user.is_staff and user.is_owner)
        self.assertTrue(self.client.login(email='owner@example.com', password='long_random_password_2'))

    def test_membership_role_checked(self):
        self.assertRejected(lambda: Membership.objects.create(user=self.broker, organization=self.org, role='owner'))


class DealRulesTest(Fixtures):
    def test_asking_price_positive(self):
        self.deal.asking_price = Decimal('-1')
        self.assertRejected(self.deal.save)

    def test_ai_limits_ordered(self):
        self.deal.ai_soft_limit_usd, self.deal.ai_hard_limit_usd = Decimal('50'), Decimal('10')
        self.assertRejected(self.deal.save)

    def test_file_needs_content(self):
        self.assertRejected(lambda: StoredFile.objects.create(deal=self.deal, category='supporting'))

    def test_adjustment_needs_applies_to(self):
        self.assertRejected(lambda: FinancialLine.objects.create(
            review=self.review, line_type='adjustment', period_label='FY2024', period_kind='fiscal_year',
            start_date=date(2024, 1, 1), end_date=date(2024, 12, 31), metric='owner_salary', amount=Decimal('1000'),
        ))

    def test_resolution_needs_note(self):
        self.assertRejected(lambda: FinancialLine.objects.create(
            review=self.review, period_label='FY2024', period_kind='fiscal_year', start_date=date(2024, 1, 1),
            end_date=date(2024, 12, 31), metric='revenue', amount=Decimal('1'), resolved_at=timezone.now(),
        ))

    def test_verified_research_needs_verifier(self):
        self.assertRejected(lambda: ResearchItem.objects.create(
            deal=self.deal, statement='Founded 2010', confidence='high', verified_at=timezone.now(),
        ))


class CollateralRulesTest(Fixtures):
    def test_one_approved_cim_per_deal(self):
        self.cim(1, status='approved')
        self.assertRejected(lambda: self.cim(2, status='approved'))

    def test_marketplace_limit_on_approval(self):
        cim = self.cim(1)
        ListingVersion.objects.create(deal=self.deal, number=1, cim=cim, marketplace='x' * 5000, overview={})
        self.assertRejected(lambda: ListingVersion.objects.create(
            deal=self.deal, number=2, cim=cim, status='approved', marketplace='x' * 4001, overview={},
        ))

    def test_critical_findings_cannot_be_waived(self):
        self.assertRejected(lambda: ReviewItem.objects.create(
            deal=self.deal, kind='finding', check_type='financial', severity='critical', message='Wrong EBITDA', status='waived',
        ))

    def test_finding_needs_severity(self):
        self.assertRejected(lambda: ReviewItem.objects.create(deal=self.deal, kind='finding', message='Something'))

    def test_no_double_booking(self):
        Slot.objects.create(organization=self.org, slot_date=date(2027, 1, 4), period='am', status='reserved')
        Slot.objects.create(organization=self.org, slot_date=date(2027, 1, 4), period='pm', status='released')
        Slot.objects.create(organization=self.org, slot_date=date(2027, 1, 4), period='pm', status='reserved')
        self.assertRejected(lambda: Slot.objects.create(organization=self.org, slot_date=date(2027, 1, 4), period='am', status='reserved'))

    def test_publish_gate(self):
        cim = self.cim(1, pages=[{'title': 'Overview'}])
        with self.assertRaisesMessage(ValidationError, 'rendered'):
            enforce_publishable(cim)
        render = StoredFile.objects.create(deal=self.deal, category='cim_pdf', storage_key='renders/1.png')
        item = ResearchItem.objects.create(deal=self.deal, statement='Founded 2010', confidence='high')
        cim.pages = [{'title': 'Overview', 'render_file_id': str(render.id), 'research_item_ids': [str(item.id)]}]
        with self.assertRaisesMessage(ValidationError, 'verified'):
            enforce_publishable(cim)
        item.verified_by, item.verified_at = self.broker, timezone.now()
        item.save()
        self.assertTrue(enforce_publishable(cim))


class JobTest(Fixtures):
    def test_idempotent_create_and_blocked_run(self):
        job, created = create_job(kind='slide_render', idempotency_key='render-1', deal=self.deal)
        again, created_again = create_job(kind='slide_render', idempotency_key='render-1', deal=self.deal)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(job.id, again.id)
        self.assertEqual(run_job.run(str(job.id)), 'blocked')
        job.refresh_from_db()
        self.assertEqual(job.attempts, 1)

    def test_retry_limit(self):
        job = Job.objects.create(kind='slide_render', idempotency_key='render-2', attempts=3, max_attempts=3)
        self.assertEqual(run_job.run(str(job.id)), 'failed')
        self.assertRejected(lambda: Job.objects.create(kind='x', idempotency_key='render-3', attempts=4, max_attempts=3))


class PostgresTriggerTest(Fixtures):
    def assertTriggerBlocks(self, action, message):
        with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
            action()

    def test_approved_cim_is_locked(self):
        cim = self.cim(1, status='approved')
        cim.template_key = 'changed'
        self.assertTriggerBlocks(cim.save, 'approved versions are locked')
        self.assertTriggerBlocks(cim.delete, 'cannot be deleted')

    def test_approved_cim_can_be_superseded(self):
        cim = self.cim(1, status='approved')
        cim.status = 'superseded'
        cim.save()
        cim.refresh_from_db()
        self.assertEqual(cim.status, 'superseded')

    def test_audit_log_is_append_only(self):
        event = AuditEvent.objects.create(action='deal.created', object_type='deal', object_id=str(self.deal.id))
        event.action = 'edited'
        self.assertTriggerBlocks(event.save, 'append-only')
        self.assertTriggerBlocks(event.delete, 'append-only')

    def test_views_exist(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT code, brand FROM v_deal_overview')
            self.assertEqual(cursor.fetchall(), [('WC-001', 'Website Closers')])
