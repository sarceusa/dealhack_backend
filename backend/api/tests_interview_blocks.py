"""Interview structure is safe to edit while others write to it (Track A1).

The broker's editor sends the rows it removed (`removed: [{_id, rowVersion}]`); rows it does not know about (added by
the seller, an approved suggestion or the AI after the editor loaded) are kept, after the row they follow. New rows
carry a temporary id so the editor can match the saved row. Picture and chart blocks may have no caption."""
from django.db.models import F
from django.test import Client

from deals.completeness import followup_candidates
from deals.models import Deal
from interviews.models import Question

from .testing import ApiTestBase


class InterviewStructureTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.seller = Client(enforce_csrf_checks=True)

    def rows(self):
        return [dict(q) for q in self.client.get(self.url).json()['deal']['interview']['questions']]

    def save(self, questions, **extra):
        response = self.send('patch', f'{self.url}/interview', {'questions': questions, **extra})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def added_elsewhere(self, after, text='Added while the editor was open', **fields):
        """A row the editor never saw, stored right after `after` (as a seller block or an approved suggestion is)."""
        anchor = Question.objects.get(id=after['_id'])
        Question.objects.filter(interview=anchor.interview, position__gt=anchor.position).update(position=F('position') + 1)
        return Question.objects.create(interview=anchor.interview, section_title=anchor.section_title,
                                       section_position=anchor.section_position, position=anchor.position + 1,
                                       prompt=text, is_required=False, **fields)

    # ---- explicit removals -------------------------------------------------------------------------------

    def test_removed_rows_are_deleted_and_rows_the_editor_never_saw_are_kept(self):
        loaded = self.rows()
        gone = loaded[1]
        unseen = self.added_elsewhere(loaded[3])  # added after the editor loaded: not in its list
        keep = [q for q in loaded if q['_id'] != gone['_id']]
        body = self.save(keep, removed=[{'_id': gone['_id'], 'rowVersion': gone['rowVersion']}])
        ids = [q['_id'] for q in body['deal']['interview']['questions']]
        self.assertNotIn(gone['_id'], ids)
        self.assertIn(str(unseen.id), ids)
        self.assertEqual(ids.index(str(unseen.id)), ids.index(loaded[3]['_id']) + 1)  # still right after its row

    def test_a_row_the_editor_never_saw_follows_its_anchor_into_another_section(self):
        loaded = self.rows()
        anchor = loaded[2]
        unseen = self.added_elsewhere(anchor, settings={'anchorId': anchor['_id']})
        moved = dict(anchor, section='Moved by the broker')
        rest = [q for q in loaded if q['_id'] != anchor['_id']]
        body = self.save(rest + [moved], removed=[])
        saved = body['deal']['interview']['questions']
        ids = [q['_id'] for q in saved]
        self.assertEqual(ids[-2:], [anchor['_id'], str(unseen.id)])
        self.assertEqual(saved[-1]['section'], 'Moved by the broker')

    def test_a_removed_row_the_seller_answered_meanwhile_is_kept(self):
        token = self.invite()
        loaded = self.rows()
        target = next(q for q in loaded if q['kind'] == 'question')
        self.seller.get(f'/api/seller/{token}')
        csrf = self.seller.cookies['csrftoken'].value
        answered = self.seller.patch(f'/api/seller/{token}/answers', {'answers': [{'id': target['_id'], 'answer': 'Seller wrote this'}]},
                                     content_type='application/json', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(answered.status_code, 200, answered.content)

        keep = [q for q in loaded if q['_id'] != target['_id']]
        body = self.save(keep, removed=[{'_id': target['_id'], 'rowVersion': target['rowVersion']}])
        self.assertEqual(body['keptRows'], [target['_id']])
        self.assertIn('kept', body['notice'])
        row = next(q for q in body['deal']['interview']['questions'] if q['_id'] == target['_id'])
        self.assertEqual(row['answer'], 'Seller wrote this')

    def test_without_removed_a_row_left_out_is_still_deleted(self):
        loaded = self.rows()  # an older page or the Word import: the list is the whole interview
        body = self.save(loaded[1:])
        self.assertNotIn(loaded[0]['_id'], [q['_id'] for q in body['deal']['interview']['questions']])

    def test_new_rows_report_their_saved_id_by_their_temporary_id(self):
        loaded = self.rows()
        fresh = {'tmpId': 'tmp-1', 'text': 'A new question', 'answer': '', 'section': loaded[0]['section']}
        body = self.save(loaded + [fresh], removed=[])
        created = body['createdIds']
        self.assertEqual(list(created), ['tmp-1'])
        row = next(q for q in body['deal']['interview']['questions'] if q['_id'] == created['tmp-1'])
        self.assertEqual(row['text'], 'A new question')

    def test_a_new_row_sent_twice_is_saved_once(self):
        # The same save can arrive twice: a request retried after its reply was lost, or the last save sent as the tab
        # closes while an autosave is on its way. The row is created once and the second save updates it.
        loaded = self.rows()
        fresh = {'tmpId': 'tmp-2', 'text': 'Asked once', 'answer': '', 'section': loaded[0]['section']}
        first = self.save(loaded + [fresh], removed=[])
        again = self.save(loaded + [dict(fresh, text='Asked once, edited')], removed=[])
        self.assertEqual(again['createdIds'], first['createdIds'])
        texts = [q['text'] for q in again['deal']['interview']['questions']]
        self.assertEqual(texts.count('Asked once, edited'), 1)
        self.assertNotIn('Asked once', texts)

    def test_the_temporary_id_is_forgotten_once_the_editor_uses_the_saved_id(self):
        loaded = self.rows()
        fresh = {'tmpId': 'tmp-3', 'text': 'Asked once', 'answer': '', 'section': loaded[0]['section']}
        saved_id = self.save(loaded + [fresh], removed=[])['createdIds']['tmp-3']
        row = Question.objects.get(id=saved_id)
        self.assertEqual(row.settings.get('tmpId'), 'tmp-3')
        snapshot = row.interview.versions.order_by('-number').first().snapshot
        self.assertNotIn('tmpId', str(snapshot))  # bookkeeping only: never part of a version
        self.save(self.rows(), removed=[])
        self.assertNotIn('tmpId', Question.objects.get(id=saved_id).settings)

    def test_removed_ids_from_another_deal_are_ignored(self):
        foreign = self.create_deal(companyName='Other Co')
        foreign_row = Question.objects.filter(interview__deal_id=foreign['_id']).first()
        body = self.save(self.rows(), removed=[{'_id': str(foreign_row.id), 'rowVersion': foreign_row.row_version}])
        self.assertTrue(Question.objects.filter(id=foreign_row.id).exists())
        self.assertNotIn('keptRows', body)

    # ---- block kinds ---------------------------------------------------------------------------------------

    def test_picture_and_chart_blocks_are_kept_without_a_caption(self):
        loaded = self.rows()
        section = loaded[0]['section']
        blocks = [{'tmpId': 'img', 'kind': 'image', 'text': '', 'answer': 'ignored', 'section': section, 'required': True},
                  {'tmpId': 'chart', 'kind': 'chart', 'text': '', 'answer': '', 'section': section, 'columns': ['Year', 'Revenue']}]
        body = self.save(loaded[:1] + blocks + loaded[1:], removed=[])
        saved = {q['_id']: q for q in body['deal']['interview']['questions']}
        image, chart = saved[body['createdIds']['img']], saved[body['createdIds']['chart']]
        self.assertEqual((image['kind'], image['answer'], image['required']), ('image', '', False))
        self.assertEqual((chart['kind'], chart['columns']), ('chart', ['Year', 'Revenue']))

    def test_an_empty_question_is_still_left_out(self):
        loaded = self.rows()
        body = self.save(loaded + [{'tmpId': 'blank', 'text': '  ', 'answer': '', 'section': 'S'}], removed=[])
        self.assertNotIn('createdIds', body)

    def test_notes_and_pictures_are_never_follow_up_candidates(self):
        loaded = self.rows()
        section = loaded[0]['section']
        notes = [{'kind': 'note', 'text': 'Read this first', 'answer': '', 'section': section},
                 {'kind': 'image', 'text': 'Site photo', 'answer': '', 'section': section}]
        self.save(notes + loaded, removed=[])
        texts = [r['question'] for r in followup_candidates(Deal.objects.get(id=self.deal['_id']))]
        self.assertNotIn('Read this first', texts)
        self.assertNotIn('Site photo', texts)
        self.assertTrue(texts)  # the unanswered questions are still listed

    def invite(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        response = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['sellerUrl'].rsplit('/', 1)[-1]
