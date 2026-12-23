"""Industry playbooks (D88): what a buyer of each kind of business reads first, so the CIM is about this company's
business and not a generic template. A playbook gives the storyline and each page's writer its emphasis and the KPI names
that matter; it adds no facts (the writer still writes only from the deal's material).

The playbook comes from the deal's business type (the intake), refined by its description and answers: a store selling
food is a consumer-goods brand, a services business of clinics is healthcare."""
import re

PLAYBOOKS = {
    'consumer-goods': {
        'name': 'Consumer packaged goods',
        'emphasis': ['the product range and what makes it distinctive', 'subscription and repeat purchasing',
                     'retail, marketplace and direct distribution', 'manufacturing, sourcing and fulfillment',
                     'customer retention and brand loyalty', 'product innovation', 'supply-chain considerations'],
        'kpis': ['Average order value', 'Repeat order rate', 'Subscription share', 'Channel mix', 'Customer acquisition cost',
                 'Lifetime value', 'Number of products', 'Production capacity'],
        'focus': {'business-overview': 'the brand, what it sells and the channels it sells through',
                  'products-services': 'the product range: lines, varieties, formats and what is distinctive about them',
                  'customers-market': 'who buys, how often they buy again and where demand comes from',
                  'operations-team': 'how the product is made, packed and shipped, and who runs it',
                  'suppliers-inventory': 'sourcing, manufacturing capacity, inventory and supply-chain considerations',
                  'growth-opportunities': 'new channels, products and geographies a new owner could pursue'}},
    'ecommerce': {
        'name': 'E-commerce',
        'emphasis': ['the store, its products and traffic sources', 'conversion, average order value and repeat purchasing',
                     'paid and organic marketing efficiency', 'marketplace exposure', 'fulfillment and inventory'],
        'kpis': ['Average order value', 'Conversion rate', 'Repeat order rate', 'Return on ad spend', 'Monthly sessions',
                 'Email subscribers', 'Lifetime value'],
        'focus': {'marketing-traffic': 'where visitors come from and how efficiently marketing turns them into orders',
                  'products-services': 'the product range and the products that carry sales'}},
    'saas': {
        'name': 'Software as a service',
        'emphasis': ['recurring revenue (ARR, MRR)', 'retention and churn', 'the software and its architecture',
                     'customer segments and contract sizes', 'unit economics (CAC, LTV, payback)', 'the product roadmap'],
        'kpis': ['ARR', 'MRR', 'Net revenue retention', 'Churn', 'Customers', 'ARPA', 'LTV to CAC'],
        'focus': {'business-overview': 'what the software does, for whom, and how subscriptions make its revenue',
                  'products-services': 'the product, its modules, integrations and architecture',
                  'customers-market': 'customer segments, contract sizes, retention and churn',
                  'technology-platforms': 'the stack, hosting, security and technical ownership',
                  'growth-opportunities': 'expansion revenue, new segments, pricing and integrations'}},
    'healthcare': {
        'name': 'Healthcare services',
        'emphasis': ['services and the operating footprint', 'referral channels', 'revenue and payer mix',
                     'staffing and utilization', 'licensing and compliance'],
        'kpis': ['Locations', 'Patient visits', 'Payer mix', 'Referral sources', 'Clinicians', 'Utilization'],
        'focus': {'business-overview': 'the services, locations and how patients are referred and paid for',
                  'customers-market': 'patients, referral sources and payer mix',
                  'operations-team': 'clinicians, staffing, scheduling and utilization',
                  'legal-compliance': 'licenses, accreditation and regulatory compliance'}},
    'services': {
        'name': 'Business services',
        'emphasis': ['the services and how they are priced', 'client relationships, contracts and concentration',
                     'delivery capacity and the team', 'recurring and repeat revenue', 'owner dependence'],
        'kpis': ['Clients', 'Recurring revenue', 'Contract length', 'Utilization', 'Average project value', 'Staff'],
        'focus': {'customers-market': 'clients, contracts, concentration and how new work is won',
                  'operations-team': 'delivery capacity, roles and how dependent the business is on the owner'}},
    'manufacturing': {
        'name': 'Manufacturing',
        'emphasis': ['facilities, equipment and capacity', 'production process and quality', 'customers and order book',
                     'raw materials and suppliers', 'workforce and certifications'],
        'kpis': ['Production capacity', 'Capacity utilization', 'Facility size', 'Lead time', 'Customers', 'Certifications'],
        'focus': {'operations-team': 'facilities, capacity, the production process and the workforce',
                  'suppliers-inventory': 'raw materials, suppliers, lead times and inventory',
                  'customers-market': 'who buys, order sizes, concentration and contracts'}},
    'marketplace-media': {
        'name': 'Digital media and marketplaces',
        'emphasis': ['audience and traffic', 'monetization (advertising, affiliate, commissions)', 'content or listings supply',
                     'platform risk', 'automation and owner effort'],
        'kpis': ['Monthly visitors', 'Revenue per thousand visits', 'Subscribers', 'Listings', 'Owner hours a week'],
        'focus': {'marketing-traffic': 'traffic sources, their stability and platform risk',
                  'business-overview': 'the audience, the content or listings and how they earn'}},
}
DEFAULT = 'services'
BY_INDUSTRY = {'e-commerce': 'ecommerce', 'amazon': 'ecommerce', 'saas': 'saas', 'agency': 'services',
               'wholesale': 'manufacturing', 'services': 'services', 'manufacturing': 'manufacturing'}
CONSUMER = re.compile(r'\b(food|snack|beverage|drink|coffee|tea|oat\w*|cereal|protein|flavou?rs?|skincare|cosmetic|beauty|'
                      r'supplement|vitamin|candles?|soap|pet (?:food|treats?)|recipe|ingredients?|packaged)\b', re.I)
HEALTH = re.compile(r'\b(clinic\w*|patients?|dental|dentist|physician|medical|therap\w+|referral\w*|payer|medicare|'
                    r'home health|nurs\w+)\b', re.I)
MEDIA = re.compile(r'\b(affiliate|ad revenue|adsense|display ads|newsletter|content site|blog network|page ?views|podcast)\b', re.I)


def _hits(pattern, text):
    return len({m.group(0).lower() for m in pattern.finditer(text)})


def playbook_for(deal, answers=()):
    """{'key', 'name', 'emphasis', 'kpis', 'focus'} of the deal's industry. `answers` are the seller's answer texts."""
    text = ' '.join([str(getattr(deal, 'description', '') or ''), *[str(a) for a in answers]])
    industry = str(getattr(deal, 'industry', '') or '').strip().lower()
    key = BY_INDUSTRY.get(industry)
    if key in (None, 'services') and _hits(HEALTH, text) >= 3:
        key = 'healthcare'
    elif key in (None, 'ecommerce', 'manufacturing') and _hits(CONSUMER, text) >= 3:
        key = 'consumer-goods'
    elif key in (None, 'services', 'ecommerce') and _hits(MEDIA, text) >= 2:
        key = 'marketplace-media'
    key = key or DEFAULT
    return {'key': key, **PLAYBOOKS[key]}


def focus_for(playbook, page_key):
    return (playbook.get('focus') or {}).get(page_key.removesuffix('-more'), '')
