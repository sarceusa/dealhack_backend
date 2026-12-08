from django.test import TestCase
from django.contrib.auth import get_user_model
from django.urls import reverse
from dealhack.models import ListingReference
class ReferenceTest(TestCase):
    def setUp(self):
        ListingReference.objects.create(reference_id='DH-LIST-001',example_number=1,email_subject='Example',source_file='example.docx',source_sha256='a'*64,data={'referenceId':'DH-LIST-001','exampleNumber':1,'bbs':{'tierFromSource':'Showcase'}})
    def test_auth_required(self):
        self.assertEqual(self.client.get('/api/listing-references').status_code,401)
    def test_staff_can_read(self):
        user=get_user_model().objects.create_user('staff@example.com',password='long_random_password_654',full_name='Staff',is_staff=True)
        self.client.force_login(user)
        r=self.client.get('/api/listing-references')
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()['total'],1)
