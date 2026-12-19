"""COST-09 and COST-10: the monthly optimization report. Effective cost per accepted interview, OM and listing copy;
premium escalation rate; Major findings per CIM version; time to acceptance; month-over-month change; development
agent usage kept apart. Brand administrators see their brands only; the owner sees all."""
import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal

from django.utils import timezone

from accounts.models import User
from collateral.models import CimVersion, ReviewItem
from deals.models import Deal
from interviews.models import Interview
from operations.models import AiCall, AiModel

from .testing import PASSWORD, ApiTestBase
from .tests_listings import ListingTestBase


def at(year, month, day=10):
    return timezone.make_aware(datetime(year, month, day, 12, 0))


class MonthlyReportTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = Deal.objects.get(id=self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test',
                                                         website='acme.test')['_id'])
        AiCall.objects.all().delete()
        self.cheap = AiModel.objects.create(provider='test', name='cheap', tier='economy', allows_confidential=True)
        self.top = AiModel.objects.create(provider='test', name='top', tier='premium', allows_confidential=True)

    def call(self, task, cost, when, model=None, deal=None, dev=False, ok=True):
        row = AiCall.objects.create(deal=deal or self.deal, organization=(deal or self.deal).organization, model=model or self.cheap,
                                    agent='production', task_type=task, cost_usd=Decimal(cost), succeeded=ok,
                                    routing_reason='test', is_development=dev)
        AiCall.objects.filter(id=row.id).update(created_at=when)

    def owner(self):
        if not User.objects.filter(email='owner@example.com').exists():
            User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('owner@example.com')

    def report(self, month='2026-11', **params):
        response = self.client.get('/api/reports/monthly', {'month': month, **params})
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def seed_november(self):
        nov, octo = at(2026, 11), at(2026, 10)
        self.call('interview_tailoring', '1.00', nov)
        self.call('cim_write', '6.00', nov, model=self.top)
        self.call('cim_editor_review', '2.00', nov, model=self.top)
        self.call('listing_write', '0.50', nov)
        self.call('cim_write', '9.99', nov, dev=True)              # a development agent: kept apart
        self.call('cim_write', '4.00', octo, model=self.top)       # last month
        Interview.objects.filter(deal=self.deal).update(submitted_at=nov)

    def test_cost_per_accepted_output_and_premium_rate(self):
        self.seed_november()
        self.owner()
        data = self.report().json()
        now = data['current']
        self.assertEqual(now['spendUsd'], 9.5)               # 1 + 6 + 2 + 0.5; the development call is not included
        self.assertEqual(now['calls'], 4)
        self.assertEqual(now['premiumRate'], 0.5)            # 2 of 4 calls on a premium model
        self.assertEqual(now['interviewsAccepted'], 1)
        self.assertEqual(now['costPerInterview'], 1.0)
        self.assertEqual(data['development'], {'calls': 1, 'spendUsd': 9.99})
        self.assertEqual(data['previous']['spendUsd'], 4.0)
        self.assertEqual(data['change']['spendUsd'], 5.5)
        tasks = {t['task']: t for t in data['byTask']}
        self.assertEqual(tasks['cim_write']['spendUsd'], 6.0)

    def test_csv_export_has_the_same_figures(self):
        self.seed_november()
        self.owner()
        response = self.report(format='csv')
        self.assertIn('text/csv', response['Content-Type'])
        rows = {r[0]: r[1:] for r in csv.reader(io.StringIO(response.content.decode()))}
        self.assertEqual(rows['AI spend (USD)'][0], '9.50')
        self.assertEqual(rows['Premium escalation rate'][0], '50.0%')

    def test_a_brand_admin_sees_only_their_brand_and_brokers_none(self):
        self.seed_november()
        other = Deal.objects.create(organization=self.sf, broker=self.broker, code='SF-9001', company_name='Other brand',
                                    owner_name='O', owner_email='o@o.test', industry='Other', website='o.test')
        self.call('cim_write', '100.00', at(2026, 11), deal=other)
        self.assertEqual(self.client.get('/api/reports/monthly', {'month': '2026-11'}).status_code, 403)  # a broker
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.report().json()['current']['spendUsd'], 9.5)
        self.owner()
        self.assertEqual(self.report().json()['current']['spendUsd'], 109.5)

    def test_an_invalid_month_is_refused(self):
        self.owner()
        self.assertEqual(self.client.get('/api/reports/monthly', {'month': '2026-13'}).status_code, 400)


class ReportQualityTest(ListingTestBase):
    def test_major_findings_per_version_and_time_to_acceptance(self):
        self.approve_cim()
        cim = CimVersion.objects.get(deal_id=self.deal['_id'], status='approved')
        month = timezone.localtime(cim.approved_at).strftime('%Y-%m')
        Deal.objects.filter(id=self.deal['_id']).update(created_at=cim.approved_at - timedelta(days=19))
        ReviewItem.objects.filter(deal_id=self.deal['_id']).delete()
        ReviewItem.objects.create(deal_id=self.deal['_id'], cim=cim, kind='finding', check_type='editorial',
                                  severity='major', message='Weak claim', status='waived')
        versions = CimVersion.objects.filter(deal_id=self.deal['_id']).count()
        if not User.objects.filter(email='owner@example.com').exists():
            User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('owner@example.com')
        data = self.client.get('/api/reports/monthly', {'month': month}).json()['current']
        self.assertEqual(data['omsAccepted'], 1)
        self.assertEqual(data['cimVersions'], versions)
        self.assertEqual(data['majorFindingsPerVersion'], round(1 / versions, 2))
        self.assertEqual(data['medianDaysToAcceptance'], 19.0)
