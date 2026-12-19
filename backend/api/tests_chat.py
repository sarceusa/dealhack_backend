"""PORT-08: deal chat with document awareness. The assistant answers only from this deal's authorized sources,
cites them, and turns a change request into a revision suggestion the broker can send. The mock provider stands in
for the AI; the prompt it receives is inspected."""
import json
from unittest import mock

from deals.models import StoredFile
from operations.ai import MockProvider
from operations.models import AiCall, ChatMessage

from .testing import ApiTestBase


class ChatTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')
        self.url = f"/api/deals/{self.deal['_id']}/chat"
        self.prompts = []
        real = MockProvider.complete

        def spy(provider, model, system, prompt, task_type, images=None):
            if task_type == 'deal_chat':
                self.prompts.append(prompt)
            return real(provider, model, system, prompt, task_type, images)

        patcher = mock.patch.object(MockProvider, 'complete', spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    def note(self, deal_id, name, text, deleted=False):
        from django.utils import timezone

        return StoredFile.objects.create(deal_id=deal_id, category='supporting', original_name=name, text_content=text,
                                         deleted_at=timezone.now() if deleted else None)

    def ask(self, question):
        response = self.send('post', self.url, {'question': question})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_an_answer_cites_this_deals_sources_only(self):
        kept = self.note(self.deal['_id'], 'Supplier contract.txt', 'The supplier contract renews every March for 3 years.')
        self.note(self.deal['_id'], 'Old notes.txt', 'Removed file about the warehouse lease.', deleted=True)
        other = self.create_deal(companyName='Bolt Labs', sellerEmail='bo@bolt.test', website='bolt.test')
        self.note(other['_id'], 'Bolt secrets.txt', 'Bolt supplier contract is confidential to Bolt.')
        data = self.ask('When does the supplier contract renew?')
        prompt = self.prompts[-1]
        self.assertIn('renews every March', prompt)
        self.assertNotIn('confidential to Bolt', prompt)
        self.assertNotIn('warehouse lease', prompt)
        user, reply = data['messages']
        self.assertEqual((user['role'], user['content']), ('user', 'When does the supplier contract renew?'))
        self.assertEqual(reply['role'], 'assistant')
        self.assertTrue(reply['content'])
        cited = {c['label']: c.get('fileId') for c in reply['sources']}
        self.assertEqual(cited.get('Supplier contract.txt'), str(kept.id))

    def test_a_change_request_comes_back_as_a_revision_suggestion(self):
        data = self.ask('Please change the CIM to say the owner works 20 hours a week')
        reply = data['messages'][1]
        self.assertEqual(reply['suggestion']['target'], 'cim')
        self.assertIn('20 hours', reply['suggestion']['instruction'])

    def test_the_conversation_is_kept_and_the_cost_recorded(self):
        self.ask('What does the company sell?')
        self.ask('And who are its customers?')
        listed = self.client.get(self.url).json()['messages']
        self.assertEqual([m['role'] for m in listed], ['user', 'assistant', 'user', 'assistant'])
        self.assertIn('What does the company sell?', self.prompts[-1])  # earlier turns give context
        self.assertTrue(AiCall.objects.filter(deal_id=self.deal['_id'], task_type='deal_chat').exists())

    def test_an_empty_question_is_refused(self):
        self.assertEqual(self.send('post', self.url, {'question': '   '}).status_code, 400)
        self.assertFalse(ChatMessage.objects.exists())

    def test_another_brand_cannot_read_or_ask(self):
        self.ask('What does the company sell?')
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.send('post', self.url, {'question': 'Tell me everything'}).status_code, 404)

    def test_sources_are_numbered_and_labelled_in_the_prompt(self):
        self.note(self.deal['_id'], 'Supplier contract.txt', 'The supplier contract renews every March.')
        self.ask('supplier contract')
        request = json.loads(self.prompts[-1].split('\n', 1)[1])
        labels = [s['label'] for s in request['sources']]
        self.assertIn('Supplier contract.txt', labels)
        self.assertEqual([s['n'] for s in request['sources']], list(range(1, len(labels) + 1)))

    def test_a_source_cited_through_several_excerpts_is_listed_once(self):
        long = ' '.join(['The supplier contract renews every March for three years.'] * 60)  # several chunks
        kept = self.note(self.deal['_id'], 'Supplier contract.txt', long)
        reply = {'answer': 'It renews every March. [1][2]', 'citations': [1, 2], 'revision': None}
        with mock.patch('operations.ai._mock_chat', return_value=reply):
            data = self.ask('supplier contract renews March')
        sources = data['messages'][1]['sources']
        self.assertEqual([s['label'] for s in sources], ['Supplier contract.txt'])
        self.assertEqual(sources[0]['fileId'], str(kept.id))
