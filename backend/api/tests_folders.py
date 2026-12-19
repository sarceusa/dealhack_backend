"""Deal folders: one place per deal with its calls, interview, CIM, listing, Q&A, financial and other files."""
from deals.models import CallRecord

from .testing import ApiTestBase


class DealFolderTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def test_a_folder_groups_the_deals_files_and_lists_its_calls(self):
        statement = self.upload_statement('statements.pdf')
        CallRecord.objects.create(user=self.broker, deal_id=self.deal['_id'], recording_id=1, title='Intro call',
                                  invitees=[{'name': 'Ann', 'email': 'ann@acme.test', 'external': True}], state='filed',
                                  share_url='https://fathom.video/share/1')
        folder = self.client.get(f'{self.url}/folder').json()['folder']
        financial = next(s for s in folder['sections'] if s['key'] == 'financial')
        self.assertEqual([f['_id'] for f in financial['files']], [statement['_id']])
        self.assertEqual(folder['calls'][0]['title'], 'Intro call')
        self.assertEqual(folder['interview']['download'], f"/deals/{self.deal['_id']}/interview.docx")
        self.assertTrue(any(n['name'] == 'First-call transcript' for n in folder['notes']))
        self.assertEqual([s['key'] for s in folder['sections']][:3], ['first_call', 'interview', 'financial'])

    def test_another_brands_broker_cannot_open_the_folder(self):
        self.sign_out()
        self.make_user('sf@example.com', 'Sam Sf', self.sf, 'broker')
        self.sign_in('sf@example.com')
        self.assertEqual(self.client.get(f'{self.url}/folder').status_code, 404)


class FolderListTest(ApiTestBase):
    """All folders (D72): one entry per deal the user can see, with its counts, for the Drive-style page."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def test_every_visible_deal_is_a_folder_with_its_counts(self):
        self.upload_statement('statements.pdf')
        CallRecord.objects.create(user=self.broker, deal_id=self.deal['_id'], recording_id=7, title='Intro call',
                                  invitees=[], state='filed')
        folders = self.client.get('/api/folders').json()['folders']
        mine = next(f for f in folders if f['_id'] == self.deal['_id'])
        self.assertEqual(mine['code'], self.deal['code'])
        self.assertEqual(mine['calls'], 1)
        self.assertGreaterEqual(mine['files'], 1)
        self.assertTrue(mine['updatedAt'])
        self.assertIn('broker', mine)

    def test_another_brands_broker_does_not_see_the_folder(self):
        self.sign_out()
        self.make_user('sf2@example.com', 'Sam Sf', self.sf, 'broker')
        self.sign_in('sf2@example.com')
        ids = [f['_id'] for f in self.client.get('/api/folders').json()['folders']]
        self.assertNotIn(self.deal['_id'], ids)

    def test_a_folder_has_a_voice_notes_section(self):
        folder = self.client.get(f"/api/deals/{self.deal['_id']}/folder").json()['folder']
        self.assertIn('voice', [s['key'] for s in folder['sections']])


class FolderZipTest(ApiTestBase):
    """D75: a deal's folder as a ZIP with the same tree the browser writes to the user's DealHack folder."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Maple: Hollow Co.')
        self.url = f"/api/deals/{self.deal['_id']}"

    def names(self, response):
        import io
        import zipfile

        return set(zipfile.ZipFile(io.BytesIO(b''.join(response.streaming_content if response.streaming else [response.content]))).namelist())

    def test_the_folder_response_names_the_brand(self):
        self.assertEqual(self.client.get(f'{self.url}/folder').json()['folder']['deal']['brand'], 'Website Closers')

    def test_the_zip_holds_the_deal_tree(self):
        self.upload_statement('statements.pdf')
        CallRecord.objects.create(user=self.broker, deal_id=self.deal['_id'], recording_id=3, title='Intro call', invitees=[],
                                  state='filed', summary='Revenue grew.', started_at='2026-12-16T15:00:00Z')
        response = self.client.get(f'{self.url}/folder.zip')
        self.assertEqual(response.status_code, 200)
        self.assertIn('zip', response['Content-Type'])
        base = f"Website Closers/{self.deal['code']} Maple Hollow Co/"
        names = self.names(response)
        self.assertIn(base + '05 Financials/statements.pdf', names)
        self.assertIn(base + '01 Calls (Fathom)/2026-12-16 Intro call.md', names)
        self.assertTrue(any(n.startswith(base + '02 Seller interview/Seller Interview v') and n.endswith('.docx') for n in names))
        self.assertIn(base + '04 Listing/', names)  # every subfolder, even empty

    def test_deleted_files_are_left_out(self):
        from deals.models import StoredFile
        from django.utils import timezone

        self.upload_statement('statements.pdf')
        StoredFile.objects.filter(original_name='statements.pdf').update(deleted_at=timezone.now())
        self.assertFalse(any(n.endswith('statements.pdf') for n in self.names(self.client.get(f'{self.url}/folder.zip'))))

    def test_another_brands_broker_gets_404(self):
        self.sign_out()
        self.make_user('sfz@example.com', 'Sam Sf', self.sf, 'broker')
        self.sign_in('sfz@example.com')
        self.assertEqual(self.client.get(f'{self.url}/folder.zip').status_code, 404)
