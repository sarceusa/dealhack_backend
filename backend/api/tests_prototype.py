"""Phase 1 of the client prototype (G1.6.2): financial review, the validity model (stale approvals),
CIM QA waivers and design directions, and the administrative tier override."""
from collateral.models import CimVersion, ListingInfo, ReviewItem
from deals.financials import is_material_conflict
from decimal import Decimal

from .tests_cim import CimTestBase
from .tests_financials import GOOD
from .tests_listings import GOOD as LISTING, ListingTestBase

THREE_YEARS = [{**GOOD[0], 'year': 2023}, *GOOD]
# Components that calculate to EBITDA 250,000 and SDE 300,000 for 2024 (matching the reported figures).
COMPONENTS = {'netIncome': 200000, 'interest': 10000, 'taxes': 25000, 'da': 15000, 'ownerComp': 50000}


class FinancialReviewTest(CimTestBase):
    def save(self, rows=THREE_YEARS, **extra):
        return self.send('patch', f'{self.url}/financials', {'financials': rows, **extra})

    def test_threshold(self):
        self.assertFalse(is_material_conflict(Decimal('50000'), Decimal('51000')))     # exactly $1,000
        self.assertTrue(is_material_conflict(Decimal('50000'), Decimal('51001')))
        self.assertFalse(is_material_conflict(Decimal('100000'), Decimal('101010')))   # 1% of the larger value
        self.assertTrue(is_material_conflict(Decimal('100000'), Decimal('102000')))
        self.assertFalse(is_material_conflict(Decimal('1000000'), Decimal('1009000')))  # < 1% of the larger
        self.assertFalse(is_material_conflict(None, Decimal('5')))

    def test_blank_is_unknown_and_negatives_kept(self):
        self.upload_statement()
        rows = [{**THREE_YEARS[0], 'ebitda': '', 'grossProfit': None}, {**GOOD[0], 'ebitda': '(5,000)'}, GOOD[1]]
        body = self.save(rows).json()
        first = body['deal']['financials'][0]
        self.assertIsNone(first['ebitda'])
        self.assertIsNone(first['grossProfit'])
        self.assertEqual(body['deal']['financials'][1]['ebitda'], -5000.0)

    def test_conflict_blocks_until_resolved(self):
        self.upload_statement()
        rows = [THREE_YEARS[0], {**GOOD[0], **COMPONENTS, 'sde': 340000}, GOOD[1]]
        body = self.save(rows).json()
        review = body['deal']['financialReview']
        self.assertEqual(review['status'], 'discrepancies')
        self.assertEqual(len(review['conflicts']), 1)
        conflict = review['conflicts'][0]
        self.assertEqual((conflict['metric'], conflict['reported'], conflict['calculated']), ('SDE', 340000.0, 300000.0))
        self.assertEqual(self.send('post', f'{self.url}/financials/approve').status_code, 400)

        resolve = f"{self.url}/financials/conflicts/{conflict['_id']}/resolve"
        self.assertEqual(self.send('post', resolve, {'note': ''}).status_code, 400)
        resolved = self.send('post', resolve, {'note': 'Tax return is authoritative; P&L SDE included a one-off.'})
        self.assertEqual(resolved.status_code, 200, resolved.content)
        self.assertEqual(resolved.json()['financial']['status'], 'ready')

        # Saving the same figures again keeps the documented resolution.
        self.assertEqual(self.save(rows).json()['financial']['status'], 'ready')
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)

    def test_addbacks_need_evidence_and_adjust_sde(self):
        statement = self.upload_statement()
        addback = {'period': 2025, 'description': 'Owner health insurance', 'amount': 12000, 'appliesTo': 'sde',
                   'accepted': True}
        refused = self.save(addbacks=[addback])
        self.assertEqual(refused.status_code, 400)
        self.assertIn('supports it', refused.json()['error'])
        body = self.save(addbacks=[{**addback, 'evidenceFileId': statement['_id']}]).json()
        review = body['deal']['financialReview']
        self.assertEqual(review['addbacks'][0]['evidenceName'], 'statements.pdf')
        latest = next(p for p in review['periods'] if p['year'] == 2025)
        self.assertEqual(latest['adjustedSde'], 362000.0)
        # A later save without the key keeps the add-back schedule.
        self.assertEqual(len(self.save().json()['deal']['financialReview']['addbacks']), 1)

    def test_non_usd_needs_fx(self):
        self.upload_statement()
        self.assertEqual(self.save(currency='CAD').status_code, 400)
        body = self.save(currency='CAD', fxRate='0.73', fxAsOf='2026-11-30', fxSource='Bank of Canada').json()
        self.assertEqual(body['deal']['financialReview']['currency'], 'CAD')
        self.assertEqual(body['financial']['status'], 'ready')


class StaleApprovalTest(ListingTestBase):
    def test_new_financials_make_cim_and_listing_stale(self):
        self.approve_cim()
        deal = self.approve_listing()
        self.assertEqual({k: deal['validity'][k]['state'] for k in ('finReview', 'cim', 'listing')},
                         {'finReview': 'current', 'cim': 'current', 'listing': 'current'})

        changed = [{**GOOD[0], 'revenue': 1100000}, GOOD[1]]
        body = self.send('patch', f'{self.url}/financials', {'financials': changed}).json()
        validity = body['deal']['validity']
        self.assertEqual(validity['finReview']['state'], 'stale')
        self.assertIn('v1 → v2', validity['finReview']['reason'])
        self.assertEqual(validity['cim']['state'], 'stale')
        self.assertEqual(validity['listing']['state'], 'stale')

        refused = self.send('patch', f'{self.url}/listings', LISTING)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('out of date', refused.json()['error'])
        self.assertEqual(self.launch().status_code, 409)

        # Approving the new financials still leaves the CIM stale until it is rebuilt and approved.
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        self.assertEqual(self.client.get(self.url).json()['deal']['validity']['cim']['state'], 'stale')
        self.save_pages()
        # The page's "20%" growth no longer follows from the new revenue: the Principal Editor flags it (Major); the
        # broker checks it with the seller and waives it.
        findings = self.client.get(self.url).json()['deal']['cim']['findings']
        self.assertEqual([(f['severity'], f['source']) for f in findings], [('major', 'editor')], findings)
        self.assertIn('20%', findings[0]['message'])
        self.assertEqual(self.send('post', f"{self.url}/cim/findings/{findings[0]['_id']}/waive",
                                   {'reason': 'Growth figure confirmed with the seller.'}).status_code, 200)
        approved = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        validity = self.client.get(self.url).json()['deal']['validity']
        self.assertEqual(validity['cim']['state'], 'current')
        self.assertEqual(validity['listing']['state'], 'stale')  # approved against the older CIM
        self.approve_listing()
        self.assertEqual(self.client.get(self.url).json()['deal']['validity']['listing']['state'], 'current')


class CimQaTest(CimTestBase):
    def finding(self, severity):
        cim = CimVersion.objects.filter(deal_id=self.deal['_id']).order_by('-number').first()
        return ReviewItem.objects.create(deal_id=self.deal['_id'], cim=cim, kind='finding', check_type='visual',
                                         severity=severity, message=f'{severity} layout problem')

    def test_major_must_be_waived_critical_cannot(self):
        self.make_ready()
        self.save_pages()
        major, critical = self.finding('major'), self.finding('critical')
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409)

        waive = f'{self.url}/cim/findings/{{}}/waive'
        self.assertEqual(self.send('post', waive.format(critical.id), {'reason': 'Looks fine to me honestly'}).status_code, 409)
        self.assertEqual(self.send('post', waive.format(major.id), {'reason': 'short'}).status_code, 400)
        waived = self.send('post', waive.format(major.id), {'reason': 'Table overflow is intentional on the appendix page'})
        self.assertEqual(waived.status_code, 200, waived.content)
        finding = next(f for f in waived.json()['deal']['cim']['findings'] if f['_id'] == str(major.id))
        self.assertEqual((finding['status'], finding['waivedBy']), ('waived', 'Bea Broker'))

        self.assertIn('critical', self.send('post', f'{self.url}/cim/approve').json()['error'])
        critical.status = 'fixed'
        critical.save()
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

    def test_only_assigned_broker_waives(self):
        self.make_ready()
        self.save_pages()
        major = self.finding('major')
        self.sign_out()
        self.sign_in('admin@example.com')
        response = self.send('post', f'{self.url}/cim/findings/{major.id}/waive', {'reason': 'Admin thinks this is fine'})
        self.assertEqual(response.status_code, 403)

    def test_no_broker_design_choice_and_unchanged_saves_are_not_rendered_again(self):
        # The SOW excludes broker-selectable OM themes: the brand's colours apply; a design sent by an older page is ignored.
        self.make_ready()
        first = self.save_pages().json()['deal']['cim']
        self.assertNotIn('designs', first)
        from .tests_cim import fake_renders
        with fake_renders():
            same = self.send('patch', f'{self.url}/cim', {'design': 'copper'})
        self.assertEqual(same.status_code, 200, same.content)
        self.assertEqual(same.json()['deal']['cim']['number'], 1)
        self.assertIn('nothing to render again', same.json()['notice'])

    def test_revision_category(self):
        self.make_ready()
        self.save_pages()
        from unittest import mock
        from .tests_cim import fake_render
        with mock.patch('collateral.cim.pptx_to_pdf', side_effect=fake_render):
            body = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'On page 2 show the EBITDA margin'}).json()
        self.assertEqual(body['deal']['cim']['revisionRequests'][0]['category'], 'Financial presentation')
        self.assertEqual(self.send('post', f'{self.url}/cim/revisions',
                                   {'instruction': 'Rewrite page 1', 'category': 'Bogus'}).status_code, 400)


class TierOverrideTest(ListingTestBase):
    def setUp(self):
        super().setUp()
        self.approve_cim()
        self.approve_listing()
        self.assertEqual(self.launch().status_code, 200)
        self.tier_url = f'{self.url}/launch/tier'

    def test_admin_only_with_reason_and_evidence(self):
        evidence = self.upload_statement('broker-agreement.pdf', 'supporting')
        body = {'tierOverride': 'diamond', 'reason': 'Owner approved Diamond placement in the engagement letter',
                'evidenceFileId': evidence['_id']}
        self.assertEqual(self.send('post', self.tier_url, body).status_code, 403)  # broker
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.send('post', self.tier_url, {**body, 'evidenceFileId': None}).status_code, 400)
        self.assertEqual(self.send('post', self.tier_url, {**body, 'reason': 'because'}).status_code, 400)
        response = self.send('post', self.tier_url, body)
        self.assertEqual(response.status_code, 200, response.content)
        listings = response.json()['deal']['listings']
        self.assertEqual((listings['tier'], listings['computedTier']), ('diamond', 'showcase'))
        self.assertEqual(listings['tierOverride']['by'], 'Ada Admin')
        self.assertEqual(response.json()['deal']['validity']['schedule']['state'], 'current')

        # A change to the tier inputs makes the override stale until it is confirmed again.
        from deals.models import Deal
        Deal.objects.filter(id=self.deal['_id']).update(asking_price=2500000)
        schedule = self.client.get(self.url).json()['deal']['validity']['schedule']
        self.assertEqual(schedule['state'], 'stale')
        self.assertIn('Tier inputs changed', schedule['reason'])
        self.assertEqual(self.send('post', self.tier_url, body).status_code, 200)
        self.assertEqual(self.client.get(self.url).json()['deal']['validity']['schedule']['state'], 'current')

        cleared = self.send('post', self.tier_url, {'tierOverride': None}).json()['deal']['listings']
        self.assertEqual((cleared['tier'], cleared['tierOverride']), ('showcase', None))
        self.assertIsNone(ListingInfo.objects.get(listing__deal_id=self.deal['_id']).override_inputs_hash)

    def test_an_admin_of_another_brand_is_only_a_broker_here(self):
        from accounts.models import Membership

        # The broker of this Website Closers deal also administers SellerForce: no admin powers over this deal.
        Membership.objects.create(user=self.broker, organization=self.sf, role=Membership.Role.ADMIN)
        evidence = self.upload_statement('broker-agreement.pdf', 'supporting')
        body = {'tierOverride': 'diamond', 'reason': 'Owner approved Diamond placement in the engagement letter',
                'evidenceFileId': evidence['_id']}
        self.assertEqual(self.send('post', self.tier_url, body).status_code, 403)
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'admin_ack'}).status_code, 403)

    def test_open_price_uses_verified_sde(self):
        from collateral.listing_rules import tier
        from deals.models import Deal

        deal = Deal.objects.get(id=self.deal['_id'])
        deal.price_type, deal.reported_earnings = 'open', 9_000_000  # the unverified intake figure is ignored
        code, reason = tier(deal)
        self.assertEqual(code, 'showcase')
        self.assertIn('verified SDE', reason)

    def test_bbs_title_derived_when_blank(self):
        from collateral.listing_rules import derive_bbs_title

        title = 'Premium Outdoor Gear eCommerce Brand Since 2016 | 22% Repeat Orders | Seller Financing'
        self.assertEqual(derive_bbs_title(title), 'Premium Outdoor Gear eCommerce Brand Since 2016 | 22% Repeat Orders')
        self.assertLessEqual(len(derive_bbs_title('word ' * 40)), 70)
