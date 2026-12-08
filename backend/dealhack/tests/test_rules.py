from django.test import SimpleTestCase
from dealhack.services.layout import validate_slide
from dealhack.services.model_policy import choose_model,NoCompliantModel
from dealhack.services.quality import validate_titles,bbs_tier
class RulesTest(SimpleTestCase):
    def test_title_limits(self):
        self.assertEqual(validate_titles('a'*140,'b'*70,'c'*70),[])
        self.assertEqual(len(validate_titles('a'*141,'b'*71,'c'*71)),3)
    def test_diamond(self):
        self.assertEqual(bbs_tier(7_000_001),'Diamond')
        self.assertEqual(bbs_tier(7_000_000),'Showcase')
        self.assertEqual(bbs_tier(earnings=2_000_001,open_price=True),'Diamond')
        self.assertEqual(bbs_tier(),'Needs administrative confirmation')
    def test_slide_geometry(self):
        self.assertEqual(validate_slide({'elements':[{'name':'title','x':1,'y':1,'w':8,'h':1,'text':'Title'}]}),[])
        self.assertTrue(validate_slide({'elements':[{'name':'bad','x':-1,'y':0,'w':1,'h':1}]}))
    def test_model_privacy(self):
        task='document_summary'
        candidates=[{'name':'free','approved':True,'benchmarks':{task:0.95},'required_scores':{task:0.9},'estimated_task_cost':0,'contract_prohibits_training_on_inputs':False,'data_retention_approved':False},{'name':'safe','approved':True,'benchmarks':{task:0.92},'required_scores':{task:0.9},'estimated_task_cost':0.2,'contract_prohibits_training_on_inputs':True,'data_retention_approved':True}]
        self.assertEqual(choose_model(task,candidates,minimum_score=0.9,confidential=True)['name'],'safe')
