"""LST-09: brand-specific marketing rules (brand settings > Marketing). Each brand sets its seller-financing phrase,
how SBA financing may be claimed, phrases its listings never use, and a closing sentence; the listing checks enforce
them and the AI listing writer receives them. A brand without rules is unaffected."""
import json
from unittest import mock

from accounts.models import User
from collateral import listing_rules
from deals.models import Deal
from operations.ai import MockProvider

from .testing import PASSWORD
from .tests_listings import GOOD, ListingTestBase

RULES = {'sellerFinancingPhrase': 'Seller financing is available to qualified buyers.', 'sbaClaims': 'never',
         'bannedPhrases': ['cash cow', 'gold mine'], 'closingLine': 'Contact us to learn more about this opportunity.'}


class BrandMarketingTest(ListingTestBase):
    def set_rules(self, org, rules=RULES):
        org.listing_rules = {**(org.listing_rules or {}), 'marketing': rules}
        org.save()

    def issues(self, **changes):
        deal = Deal.objects.get(id=self.deal['_id'])
        found = listing_rules.check(deal, {**GOOD, **changes})
        return [m for b, m in found if b], [m for b, m in found if not b]

    def test_the_brands_rules_block_banned_phrases_sba_claims_and_a_missing_closing_line(self):
        self.set_rules(self.wc)
        text = GOOD['marketplace'] + '\n\nA cash cow business with SBA financing potential.'
        blocking, _ = self.issues(marketplace=text)
        joined = ' | '.join(blocking)
        self.assertIn('"cash cow"', joined)
        self.assertIn('SBA', joined)
        self.assertIn('closing sentence', joined)
        ok = GOOD['marketplace'] + '\n\n' + RULES['closingLine']
        blocking, _ = self.issues(marketplace=ok)
        self.assertFalse([m for m in blocking if 'cash cow' in m or 'SBA' in m or 'closing sentence' in m], blocking)

    def test_seller_financing_must_use_the_brands_phrase(self):
        self.set_rules(self.wc, {**RULES, 'closingLine': ''})
        _, warnings = self.issues(marketplace=GOOD['marketplace'] + '\n\nThe seller may finance part of the price.')
        self.assertTrue(any('seller-financing phrase' in w for w in warnings), warnings)
        _, warnings = self.issues(marketplace=GOOD['marketplace'] + '\n\n' + RULES['sellerFinancingPhrase'])
        self.assertFalse(any('seller-financing phrase' in w for w in warnings), warnings)

    def test_sba_only_with_a_section_when_confirmed_claims_are_required(self):
        self.set_rules(self.wc, {'sbaClaims': 'confirmed'})
        text = GOOD['marketplace'] + '\n\nSBA financing may be available.'
        blocking, _ = self.issues(marketplace=text, overview={**GOOD['overview'], 'sbaFinancing': ''})
        self.assertTrue(any('SBA' in m for m in blocking), blocking)
        blocking, _ = self.issues(marketplace=text, overview={**GOOD['overview'], 'sbaFinancing': 'Pre-qualified for SBA.'})
        self.assertFalse(any('SBA' in m for m in blocking), blocking)

    def test_a_brand_without_rules_is_unaffected(self):
        self.set_rules(self.sf)  # another brand's rules
        blocking, warnings = self.issues(marketplace=GOOD['marketplace'] + '\n\nA cash cow business.')
        self.assertFalse(any('cash cow' in m or 'closing sentence' in m for m in blocking + warnings))

    def test_the_ai_writer_receives_the_brands_rules(self):
        self.set_rules(self.wc)
        self.approve_cim()
        prompts = []
        real = MockProvider.complete

        def spy(provider, model, system, prompt, task_type, images=None):
            if task_type == 'listing_write':
                prompts.append(prompt)
            return real(provider, model, system, prompt, task_type, images)

        with mock.patch.object(MockProvider, 'complete', spy):
            self.send('post', f'{self.url}/listings/generate', {})
        self.assertTrue(prompts)
        request = json.loads(prompts[0].split('\n', 1)[1])
        self.assertEqual(request['brandRules']['closingLine'], RULES['closingLine'])
        self.assertEqual(request['brandRules']['bannedPhrases'], RULES['bannedPhrases'])

    def test_marketing_rules_are_owner_approved_and_checked(self):
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('admin@example.com')
        url = f'/api/admin/brands/{self.wc.id}'
        self.assertEqual(self.send('patch', url, {'marketing': {**RULES, 'sbaClaims': 'sometimes'}}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'marketing': {**RULES, 'bannedPhrases': ['x'] * 31}}).status_code, 400)
        response = self.send('patch', url, {'marketing': RULES})
        self.assertEqual(response.status_code, 200, response.content)
        self.wc.refresh_from_db()
        self.assertNotIn('marketing', self.wc.listing_rules or {})  # waits for the owner
        self.assertEqual(response.json()['brand']['pendingChanges']['changes']['marketing']['sbaClaims'], 'never')
        self.sign_out()
        self.sign_in('owner@example.com')
        self.assertEqual(self.send('patch', url, {'marketing': RULES}).status_code, 200)
        self.wc.refresh_from_db()
        self.assertEqual(self.wc.listing_rules['marketing']['closingLine'], RULES['closingLine'])
