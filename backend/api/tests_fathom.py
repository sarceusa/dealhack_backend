"""Fathom calls into DealHack: each broker's own API key, the webhook and the scheduled sync, matching a call to the
broker's deal, the Meetings page and the optional automatic deal folder. Fathom is never called: urlopen is faked."""
import base64
import hashlib
import hmac
import io
import json
import time
import urllib.error
import urllib.parse
from datetime import timedelta
from unittest import mock

from django.test import Client, override_settings
from django.utils import timezone

from deals.models import CallRecord, Deal, FathomConnection, StoredFile

from .testing import ApiTestBase

SECRET = base64.b64encode(b'webhook-signing-secret').decode()
BASE = 'https://dealhack.test'


def meeting(recording_id, invitees, title='Intro call', summary='The owner wants to sell within a year.',
            transcript='Owner: We make candles.'):
    return {
        'title': title, 'meeting_title': title, 'recording_id': recording_id,
        'url': f'https://fathom.video/calls/{recording_id}', 'share_url': f'https://fathom.video/share/{recording_id}',
        'created_at': '2026-12-17T15:00:00Z', 'scheduled_start_time': '2026-12-17T14:00:00Z',
        'recording_start_time': '2026-12-17T14:01:00Z', 'recording_end_time': '2026-12-17T14:40:00Z',
        'calendar_invitees': [{'name': name, 'email': email, 'email_domain': email.split('@')[1], 'is_external': external}
                              for name, email, external in invitees],
        'recorded_by': {'name': 'Bea Broker', 'email': 'broker@example.com'},
        'default_summary': {'template_name': 'General', 'markdown_formatted': summary},
        'transcript': [{'speaker': {'display_name': 'Owner'}, 'text': transcript, 'timestamp': '00:00:05'}],
    }


class FakeFathom:
    def __init__(self, meetings=(), refuse=False):
        self.meetings, self.refuse, self.requests = list(meetings), refuse, []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = urllib.parse.urlparse(request.full_url)
        if self.refuse:
            raise urllib.error.HTTPError(request.full_url, 401, 'no', {}, io.BytesIO(b'{}'))
        if url.path.endswith('/meetings'):
            return io.BytesIO(json.dumps({'limit': 10, 'next_cursor': None, 'items': self.meetings}).encode())
        if url.path.endswith('/webhooks') and request.get_method() == 'POST':
            return io.BytesIO(json.dumps({'id': 'wh_1', 'url': json.loads(request.data)['destination_url'],
                                          'secret': f'whsec_{SECRET}'}).encode())
        if '/webhooks/' in url.path and request.get_method() == 'DELETE':
            return io.BytesIO(b'')
        raise AssertionError(f'unexpected Fathom request {request.get_method()} {request.full_url}')

    def calls(self, method, path_end):
        return [r for r in self.requests if r.get_method() == method and urllib.parse.urlparse(r.full_url).path.endswith(path_end)]


def signed(body, secret=SECRET, message_id='msg_1', timestamp=None):
    timestamp = str(int(timestamp if timestamp is not None else time.time()))
    content = f'{message_id}.{timestamp}.{body}'.encode()
    signature = base64.b64encode(hmac.new(base64.b64decode(secret), content, hashlib.sha256).digest()).decode()
    return {'HTTP_WEBHOOK_ID': message_id, 'HTTP_WEBHOOK_TIMESTAMP': timestamp, 'HTTP_WEBHOOK_SIGNATURE': f'v1,{signature}'}


@override_settings(FATHOM_WEBHOOK_BASE_URL=BASE)
class FathomTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')

    def fake(self, **kwargs):
        fake = FakeFathom(**kwargs)
        patcher = mock.patch('deals.fathom.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def connect(self, fake=None, **extra):
        fake = fake or self.fake()
        response = self.send('put', '/api/connections/fathom', {'apiKey': 'fathom-key-123', **extra})
        self.assertEqual(response.status_code, 200, response.content)
        return FathomConnection.objects.get(user=self.broker), fake

    def deliver(self, connection, payload, **headers):
        body = json.dumps(payload)
        return Client().post(f'/api/integrations/fathom/{connection.id}', body, content_type='application/json',
                             **(headers or signed(body)))

    def test_connecting_checks_the_key_stores_it_encrypted_and_sets_up_the_webhook(self):
        connection, fake = self.connect()
        self.assertNotIn('fathom-key-123', connection.key_encrypted)
        self.assertEqual(fake.calls('GET', '/meetings')[0].get_header('X-api-key'), 'fathom-key-123')
        hook = json.loads(fake.calls('POST', '/webhooks')[0].data)
        self.assertEqual(hook['destination_url'], f'{BASE}/api/integrations/fathom/{connection.id}')
        self.assertEqual(hook['triggered_for'], ['my_recordings'])
        self.assertTrue(hook['include_transcript'] and hook['include_summary'])
        status = self.client.get('/api/connections/fathom').json()['fathom']
        self.assertEqual((status['connected'], status['webhook'], status['autoCreate']), (True, True, False))
        self.assertNotIn('fathom-key-123', json.dumps(status))

    def test_a_refused_key_is_a_plain_400_and_nothing_is_kept(self):
        self.fake(refuse=True)
        response = self.send('put', '/api/connections/fathom', {'apiKey': 'wrong'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('Fathom refused the API key', response.json()['error'])
        self.assertFalse(FathomConnection.objects.exists())

    def test_disconnecting_removes_the_webhook_and_the_key(self):
        connection, fake = self.connect()
        self.assertEqual(self.send('delete', '/api/connections/fathom').status_code, 200)
        self.assertEqual(len(fake.calls('DELETE', '/webhooks/wh_1')), 1)
        self.assertFalse(FathomConnection.objects.exists())

    def test_a_call_with_the_sellers_email_is_filed_to_that_deal(self):
        connection, _ = self.connect()
        response = self.deliver(connection, meeting(101, [('Ann Owner', 'ann@acme.test', True),
                                                         ('Bea Broker', 'broker@example.com', False)]))
        self.assertEqual(response.status_code, 200, response.content)
        record = CallRecord.objects.get(recording_id=101)
        self.assertEqual((str(record.deal_id), record.state), (self.deal['_id'], 'filed'))
        stored = StoredFile.objects.get(deal_id=self.deal['_id'], category='first_call', original_name__startswith='Fathom call')
        self.assertIn('We make candles', stored.text_content)
        self.assertIn('wants to sell', stored.text_content)

    def test_a_call_is_matched_by_company_domain_but_never_by_free_mail(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(102, [('Bob', 'bob@acme.test', True)]), **{})
        self.deliver(connection, meeting(103, [('Someone', 'someone@gmail.com', True)]))
        self.assertEqual(str(CallRecord.objects.get(recording_id=102).deal_id), self.deal['_id'])
        unmatched = CallRecord.objects.get(recording_id=103)
        self.assertEqual((unmatched.deal_id, unmatched.state), (None, 'new'))

    def test_only_a_correctly_signed_recent_delivery_is_accepted(self):
        connection, _ = self.connect()
        body = json.dumps(meeting(104, [('Ann', 'ann@acme.test', True)]))
        url = f'/api/integrations/fathom/{connection.id}'
        bad = Client().post(url, body, content_type='application/json', **signed(body, secret=base64.b64encode(b'x').decode()))
        old = Client().post(url, body, content_type='application/json', **signed(body, timestamp=time.time() - 3600))
        unsigned = Client().post(url, body, content_type='application/json')
        self.assertEqual((bad.status_code, old.status_code, unsigned.status_code), (401, 401, 401))
        self.assertEqual(Client().post('/api/integrations/fathom/00000000-0000-0000-0000-000000000000', body,
                                       content_type='application/json', **signed(body)).status_code, 404)
        self.assertFalse(CallRecord.objects.exists())

    def test_a_repeated_delivery_is_one_call(self):
        connection, _ = self.connect()
        payload = meeting(105, [('Ann', 'ann@acme.test', True)])
        self.deliver(connection, payload)
        self.deliver(connection, payload)
        self.assertEqual(CallRecord.objects.filter(recording_id=105).count(), 1)
        self.assertEqual(StoredFile.objects.filter(deal_id=self.deal['_id'], original_name__startswith='Fathom call').count(), 1)

    def test_the_meetings_page_shows_only_the_brokers_own_calls_and_files_or_hides_them(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(106, [('New Seller', 'owner@newco.test', True)], title='Intro - NewCo'))
        other = self.make_user('second@example.com', 'Sam Second', self.wc, 'broker')
        CallRecord.objects.create(user=other, recording_id=999, title="Someone else's call", invitees=[])
        listed = self.client.get('/api/meetings').json()['meetings']
        self.assertEqual([m['title'] for m in listed], ['Intro - NewCo'])
        record = listed[0]
        self.assertEqual(record['state'], 'new')
        self.assertEqual(record['externals'][0]['email'], 'owner@newco.test')
        filed = self.send('post', f"/api/meetings/{record['_id']}/file", {'dealId': self.deal['_id']})
        self.assertEqual(filed.status_code, 200, filed.content)
        self.assertEqual(str(CallRecord.objects.get(recording_id=106).deal_id), self.deal['_id'])
        theirs = CallRecord.objects.get(recording_id=999)
        self.assertEqual(self.send('post', f'/api/meetings/{theirs.id}/dismiss').status_code, 404)
        self.deliver(connection, meeting(107, [('Vendor', 'sales@vendor.test', True)], title='Vendor demo'))
        vendor = CallRecord.objects.get(recording_id=107)
        self.assertEqual(self.send('post', f'/api/meetings/{vendor.id}/dismiss').status_code, 200)
        self.assertNotIn('Vendor demo', [m['title'] for m in self.client.get('/api/meetings').json()['meetings']])

    def test_a_call_cannot_be_filed_to_a_deal_the_broker_cannot_see(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(108, [('X', 'x@newco.test', True)]))
        record = CallRecord.objects.get(recording_id=108)
        self.sign_out()
        self.sign_in('other@example.com')
        theirs = self.create_deal(companyName='Other Co', sellerEmail='o@other.test')
        self.sign_out()
        self.sign_in()
        response = self.send('post', f'/api/meetings/{record.id}/file', {'dealId': theirs['_id']})
        self.assertEqual(response.status_code, 404)

    def test_a_new_deal_created_from_a_call_takes_the_call(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(109, [('Nia New', 'nia@newco.test', True)], title='Intro - NewCo'))
        record = CallRecord.objects.get(recording_id=109)
        deal = self.create_deal(companyName='NewCo', sellerName='Nia New', sellerEmail='nia@newco.test', fathomCall=str(record.id))
        record.refresh_from_db()
        self.assertEqual((str(record.deal_id), record.state), (deal['_id'], 'filed'))

    def test_automatic_folders_create_a_deal_for_a_new_seller_call(self):
        connection, _ = self.connect(autoCreate=True)
        self.deliver(connection, meeting(110, [('Nia New', 'nia@newco.test', True)], title='Intro - NewCo'))
        record = CallRecord.objects.get(recording_id=110)
        deal = Deal.objects.get(id=record.deal_id)
        self.assertEqual((deal.company_name, deal.owner_email, deal.owner_name, deal.industry, deal.broker_id),
                         ('Newco', 'nia@newco.test', 'Nia New', 'Other', self.broker.id))
        self.assertTrue(deal.interviews.exists())
        # The fixture's summary names no business section: the folder says where it came from and the interview's
        # products question waits for the AI suggestions (D98).
        self.assertEqual(deal.description, 'Created from the Fathom call "Intro - NewCo".')
        products = deal.interviews.get().questions.get(prompt__startswith='Describe the products')
        self.assertNotIn('business description', products.prefill_source or '')

    def test_an_automatic_folder_takes_only_the_business_part_of_the_call_summary(self):
        summary = ('## Meeting Purpose\n\n[Initial call to explore a sale of NewCo.](https://fathom.video/share/abc?timestamp=1.0)'
                   '\n\n## Key Takeaways\n\n- **Strong financials:** LTM revenue is \\~$9M.\n\n## Topics\n\n### Business Overview\n\n'
                   '- [**Product:** High-protein overnight oatmeal, launched in 2016.](https://fathom.video/share/abc?timestamp=9.0)\n'
                   '- **Distribution:** Sold online and in \\#1 grocery chains.\n\n### Financials & Performance\n\n- Revenue: \\~$9M.\n\n'
                   '## Next Steps\n\n- Bea will send a questionnaire.')
        connection, _ = self.connect(autoCreate=True)
        self.deliver(connection, meeting(111, [('Nia New', 'nia@newco.test', True)], title='Intro - NewCo', summary=summary))
        deal = Deal.objects.get(id=CallRecord.objects.get(recording_id=111).deal_id)
        self.assertEqual(deal.description, 'Product: High-protein overnight oatmeal, launched in 2016. '
                                           'Distribution: Sold online and in #1 grocery chains.')
        products = deal.interviews.get().questions.get(prompt__startswith='Describe the products')
        self.assertEqual(products.answer, deal.description)  # the business part answers the products question

    def test_the_interview_copies_a_typed_description_but_not_the_call_placeholder(self):
        from types import SimpleNamespace

        from deals.fathom import CALL_PLACEHOLDER
        from interviews.services import intake_answers

        prompts = ['Legal name of the business', 'Describe the products and/or services offered and who buys them.']
        typed = SimpleNamespace(website='', description='We make candles.')
        self.assertEqual(intake_answers(typed, prompts), {1: ('We make candles.', 'From intake: business description')})
        placeholder = SimpleNamespace(website='', description=CALL_PLACEHOLDER.format(title='Intro - NewCo'))
        self.assertEqual(intake_answers(placeholder, prompts), {})

    def test_the_business_part_of_a_summary(self):
        from deals.fathom import business_part

        self.assertEqual(business_part('## Summary\nThey make oats.'), '')
        self.assertEqual(business_part('### Company Background\n- Family run since 1990.\n### Sale Rationale\n- Retiring.'),
                         'Family run since 1990.')
        self.assertEqual(business_part('### Products & Services\n- Oats.\n## Next Steps\n- Call back.'), 'Oats.')
        self.assertEqual(business_part('### Financial Overview\n- Revenue $9M.\n### Deal Overview\n- Full sale.'), '')
        long = business_part('### Business Overview\n' + '\n'.join(f'- Point number {i} about the oats made here.' for i in range(60)))
        self.assertLessEqual(len(long), 1500)
        self.assertTrue(long.endswith('made here.'))

    def test_import_past_calls_and_the_scheduled_sync_read_recent_meetings(self):
        from dealhack.tasks import run_due

        connection, fake = self.connect()
        fake.meetings = [meeting(111, [('Ann', 'ann@acme.test', True)]), meeting(112, [('Z', 'z@zed.test', True)])]
        response = self.send('post', '/api/connections/fathom/sync')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['imported'], 2)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(fake.calls('GET', '/meetings')[-1].full_url).query)
        self.assertEqual(query['include_transcript'], ['true'])
        self.assertIn('created_after', query)
        FathomConnection.objects.update(last_synced_at=timezone.now() - timedelta(hours=1))
        before = len(fake.calls('GET', '/meetings'))
        run_due()
        self.assertEqual(len(fake.calls('GET', '/meetings')), before + 1)
        self.assertEqual(CallRecord.objects.count(), 2)

    # Findings of the final review.
    def test_an_internet_provider_email_domain_never_matches_a_deal(self):
        Deal.objects.filter(id=self.deal['_id']).update(owner_email='ann@bellsouth.net')
        connection, _ = self.connect()
        self.deliver(connection, meeting(201, [('Other Seller', 'bob@bellsouth.net', True)]))
        self.assertIsNone(CallRecord.objects.get(recording_id=201).deal_id)

    def test_a_domain_shared_by_two_deals_files_nothing(self):
        self.create_deal(companyName='Acme Two', sellerEmail='two@acme.test', website='acme.test')
        connection, _ = self.connect()
        self.deliver(connection, meeting(202, [('Someone', 'someone@acme.test', True)]))
        self.assertIsNone(CallRecord.objects.get(recording_id=202).deal_id)

    def test_a_call_without_outside_attendees_is_not_kept(self):
        connection, _ = self.connect()
        self.assertEqual(self.deliver(connection, meeting(203, [('Bea', 'broker@example.com', False)])).status_code, 200)
        self.assertFalse(CallRecord.objects.filter(recording_id=203).exists())

    def test_an_automatic_folder_takes_the_seller_with_a_work_address(self):
        connection, _ = self.connect(autoCreate=True)
        self.deliver(connection, meeting(204, [('Pat Personal', 'pat@gmail.com', True), ('Nia New', 'nia@newco.test', True)]))
        deal = Deal.objects.get(id=CallRecord.objects.get(recording_id=204).deal_id)
        self.assertEqual((deal.owner_email, deal.company_name), ('nia@newco.test', 'Newco'))

    def test_one_broken_call_never_stops_the_other_brokers_sync(self):
        from deals import fathom

        connection, fake = self.connect()
        FathomConnection.objects.update(last_synced_at=timezone.now() - timedelta(hours=1))
        with mock.patch.object(fathom, 'sync', side_effect=[ValueError('bad call'), 0]) as sync:
            other = self.make_user('second@example.com', 'Sam Second', self.wc, 'broker')
            FathomConnection.objects.create(user=other, key_encrypted=connection.key_encrypted,
                                            last_synced_at=timezone.now() - timedelta(hours=1))
            imported, errors = fathom.sync_due()
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(len(errors), 1)


@override_settings(FATHOM_WEBHOOK_BASE_URL=BASE)
class FathomSellerSideTest(ApiTestBase):
    """Who counts as the seller: colleagues on the broker's team domains never do (D61)."""
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')

    fake = FathomTest.fake
    connect = FathomTest.connect
    deliver = FathomTest.deliver

    def team(self, *domains):
        response = self.send('patch', '/api/connections/fathom', {'teamDomains': list(domains)})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['fathom']

    def test_colleagues_on_a_team_domain_are_never_the_seller(self):
        connection, _ = self.connect(autoCreate=True)
        self.team('websiteclosers.test')
        self.deliver(connection, meeting(301, [('Ron Colleague', 'ron@websiteclosers.test', True),
                                               ('Max Owner', 'max@casesondemand.test', True)], title='Cases on Demand'))
        deal = Deal.objects.get(id=CallRecord.objects.get(recording_id=301).deal_id)
        self.assertEqual((deal.owner_email, deal.company_name), ('max@casesondemand.test', 'Casesondemand'))
        self.deliver(connection, meeting(302, [('Ron Colleague', 'ron@websiteclosers.test', True)], title='Team sync'))
        self.assertFalse(CallRecord.objects.filter(recording_id=302).exists())

    def test_the_recorders_domain_and_the_brokers_own_domain_are_team_domains(self):
        connection, _ = self.connect(autoCreate=True)
        call = meeting(303, [('Col League', 'col@brokerage.test', True), ('Nia New', 'nia@newco.test', True)])
        call['recorded_by'] = {'name': 'Jay Broker', 'email': 'jay@brokerage.test', 'email_domain': 'brokerage.test'}
        self.deliver(connection, call)
        connection.refresh_from_db()
        self.assertEqual(set(connection.team_domains), {'brokerage.test', 'example.com'})
        deal = Deal.objects.get(id=CallRecord.objects.get(recording_id=303).deal_id)
        self.assertEqual(deal.owner_email, 'nia@newco.test')

    def test_a_call_with_several_outside_companies_waits_for_the_broker(self):
        connection, _ = self.connect(autoCreate=True)
        before = Deal.objects.count()
        self.deliver(connection, meeting(304, [('Mo Buyer', 'mo@buyerfund.test', True), ('Kay Seller', 'kay@k2health.test', True),
                                               ('Lee Lender', 'lee@lendco.test', True)], title='K2 Discussion'))
        record = CallRecord.objects.get(recording_id=304)
        self.assertEqual((record.state, record.deal_id, Deal.objects.count()), ('new', None, before))

    def test_a_team_domain_never_files_a_call_by_domain(self):
        self.create_deal(companyName='Websiteclosers', sellerEmail='ron@websiteclosers.test', website='websiteclosers.test')
        connection, _ = self.connect()
        self.team('websiteclosers.test')
        self.deliver(connection, meeting(305, [('Ron Colleague', 'ron@websiteclosers.test', True),
                                               ('Pia Owner', 'pia@freedomco.test', True)], title='Project Freedom'))
        self.assertIsNone(CallRecord.objects.get(recording_id=305).deal_id)

    def test_remove_from_deal_returns_the_call_and_drops_its_file(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(306, [('Ann Owner', 'ann@acme.test', True)]))
        record = CallRecord.objects.get(recording_id=306)
        self.assertEqual(self.send('post', f'/api/meetings/{record.id}/unfile').status_code, 200)
        record.refresh_from_db()
        self.assertEqual((record.state, record.deal_id), ('new', None))
        self.assertFalse(StoredFile.objects.filter(deal_id=self.deal['_id'], category='first_call',
                                                   original_name__startswith='Fathom call', deleted_at__isnull=True).exists())
        listed = self.client.get('/api/meetings').json()['meetings']
        self.assertEqual((listed[0]['state'], listed[0]['deal']), ('new', None))
        other = self.make_user('second@example.com', 'Sam Second', self.wc, 'broker')
        theirs = CallRecord.objects.create(user=other, recording_id=998, title='Theirs', invitees=[])
        self.assertEqual(self.send('post', f'/api/meetings/{theirs.id}/unfile').status_code, 404)

    def test_team_domains_are_checked_and_keep_the_automatic_folder_switch(self):
        self.connect(autoCreate=True)
        bad = self.send('patch', '/api/connections/fathom', {'teamDomains': ['not a domain']})
        self.assertEqual(bad.status_code, 400)
        many = self.send('patch', '/api/connections/fathom', {'teamDomains': [f'd{i}.test' for i in range(21)]})
        self.assertEqual(many.status_code, 400)
        status = self.team(' WebsiteClosers.test ', 'gmail.com', 'websiteclosers.test')
        self.assertEqual((status['teamDomains'], status['autoCreate']), (['websiteclosers.test'], True))

    def test_a_listed_call_shows_its_end_time_and_seller_side(self):
        connection, _ = self.connect()
        self.team('websiteclosers.test')
        self.deliver(connection, meeting(307, [('Ron Colleague', 'ron@websiteclosers.test', True),
                                               ('Nia New', 'nia@newco.test', True)]))
        listed = self.client.get('/api/meetings').json()['meetings'][0]
        self.assertEqual([p['email'] for p in listed['sellerSide']], ['nia@newco.test'])
        self.assertTrue(listed['endedAt'].startswith('2026-12-17T14:40'))

    def test_moving_a_call_to_another_deal_takes_its_file_along(self):
        connection, _ = self.connect()
        self.deliver(connection, meeting(308, [('Ann Owner', 'ann@acme.test', True)], title='Wrong deal call'))
        record = CallRecord.objects.get(recording_id=308)
        other = self.create_deal(companyName='Bolt Labs', sellerEmail='bo@bolt.test', website='bolt.test')
        self.assertEqual(self.send('post', f'/api/meetings/{record.id}/file', {'dealId': other['_id']}).status_code, 200)
        live = StoredFile.objects.filter(category='first_call', original_name='Fathom call: Wrong deal call', deleted_at__isnull=True)
        self.assertEqual([str(f.deal_id) for f in live], [other['_id']])


class PagedFathom(FakeFathom):
    """Serves `meetings` one per page with a next_cursor, to test a history longer than MAX_PAGES."""

    def __call__(self, request, timeout=None):
        url = urllib.parse.urlparse(request.full_url)
        if url.path.endswith('/meetings') and request.get_method() == 'GET' and self.meetings:
            self.requests.append(request)
            cursor = int((urllib.parse.parse_qs(url.query).get('cursor') or ['0'])[0])
            more = cursor + 1 < len(self.meetings)
            return io.BytesIO(json.dumps({'items': [self.meetings[cursor]], 'next_cursor': str(cursor + 1) if more else None}).encode())
        return super().__call__(request, timeout)


@override_settings(FATHOM_WEBHOOK_BASE_URL=BASE)
class FathomSyncFollowUpTest(ApiTestBase):
    """Final-review minors: long histories, late transcripts and the scheduler's own jobs."""
    connect = FathomTest.connect
    deliver = FathomTest.deliver

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')

    def fake(self, **kwargs):
        fake = PagedFathom(**kwargs)
        patcher = mock.patch('deals.fathom.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_a_history_longer_than_the_page_limit_is_read_over_several_runs(self):
        from deals import fathom

        connection, fake = self.connect()
        fake.meetings = [meeting(400 + i, [(f'Owner {i}', f'o{i}@co{i}.test', True)]) for i in range(5)]
        with mock.patch.object(fathom, 'MAX_PAGES', 2):
            fathom.sync(connection, since=timezone.now() - timedelta(days=30))
            connection.refresh_from_db()
            self.assertIsNone(connection.last_synced_at)  # cut off: the window is not closed yet
            self.assertEqual(CallRecord.objects.count(), 2)
            fathom.sync(connection)
            fathom.sync(connection)
        connection.refresh_from_db()
        self.assertEqual(CallRecord.objects.count(), 5)
        self.assertIsNotNone(connection.last_synced_at)
        self.assertEqual(connection.sync_state, {})

    def test_a_late_transcript_reaches_the_file_already_filed_on_the_deal(self):
        connection, _ = self.connect()
        early = meeting(410, [('Ann Owner', 'ann@acme.test', True)], title='Late call', summary='', transcript='')
        early['transcript'] = []
        self.deliver(connection, early)
        late = meeting(410, [('Ann Owner', 'ann@acme.test', True)], title='Late call', summary='Owner wants out by June.',
                       transcript='Owner: we ship worldwide.')
        self.deliver(connection, late, **signed(json.dumps(late), message_id='msg_2'))
        stored = StoredFile.objects.get(deal_id=self.deal['_id'], original_name='Fathom call: Late call')
        self.assertIn('we ship worldwide', stored.text_content)
        self.assertIn('wants out by June', stored.text_content)

    @override_settings(JOBS_INLINE=True, JOBS_INLINE_BACKGROUND=True, AI_TAILOR_INTERVIEWS=True)
    def test_the_scheduler_runs_an_automatic_folders_interview_job_itself(self):
        from dealhack.tasks import run_due
        from operations.models import Job

        connection, fake = self.connect(autoCreate=True)
        fake.meetings = [meeting(420, [('Nia New', 'nia@newco.test', True)], title='Intro - NewCo')]
        FathomConnection.objects.update(last_synced_at=timezone.now() - timedelta(hours=1))
        with mock.patch('dealhack.tasks._start_thread') as thread:
            run_due()
        thread.assert_not_called()  # a thread would die with the scheduler process
        job = Job.objects.get(kind='interview_ai', deal__company_name='Newco')
        self.assertNotIn(job.status, ('queued', 'running'))


class CeleryBeatTest(ApiTestBase):
    def test_the_fathom_sync_is_in_the_celery_beat_schedule(self):
        from config.celery import app

        tasks = {entry['task'] for entry in app.conf.beat_schedule.values()}
        self.assertIn('deals.fathom_sync', tasks)
