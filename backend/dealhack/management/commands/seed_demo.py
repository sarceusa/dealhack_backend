"""Build a realistic demo database for the client: brokers, admins, an owner and six fictional deals at every stage.

    POSTGRES_DB=dealhack_demo PRIVATE_MEDIA_ROOT=<folder> python manage.py seed_demo --password <shared password>

Every deal is driven through the real API (the same rules, approvals, renders and audit trail as a broker would
produce), so states such as "stale" or "ready" are genuine. All companies, people, emails and figures are
fictional. Emails are captured in memory and never sent. Refuses to run unless the database name contains "demo".
"""
import csv
import io
import re
from datetime import timedelta

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import Client
from django.test.utils import override_settings
from django.utils import timezone

from accounts.models import Membership, Organization, User

# ---- people ---------------------------------------------------------------------------------------------------
# (role, brand slug or None, email, full name). Emails use the reserved example.com domain.
PEOPLE = [
    ('owner', None, 'owner@dealhack-demo.example.com', 'Margaret Lin'),
    ('admin', 'website-closers', 'admin.websiteclosers@dealhack-demo.example.com', 'Thomas Avery'),
    ('admin', 'sellerforce', 'admin.sellerforce@dealhack-demo.example.com', 'Priya Natarajan'),
    ('admin', 'dealpipe', 'admin.dealpipe@dealhack-demo.example.com', 'Carlos Mendes'),
    ('broker', 'website-closers', 'daniel.reyes@dealhack-demo.example.com', 'Daniel Reyes'),
    ('broker', 'website-closers', 'olivia.grant@dealhack-demo.example.com', 'Olivia Grant'),
    ('broker', 'sellerforce', 'marcus.bell@dealhack-demo.example.com', 'Marcus Bell'),
    ('broker', 'dealpipe', 'hannah.kowalski@dealhack-demo.example.com', 'Hannah Kowalski'),
    ('broker', 'dealpipe', 'jamal.wright@dealhack-demo.example.com', 'Jamal Wright'),
]

# ---- deals ----------------------------------------------------------------------------------------------------
# `stage` is how far the seed takes the deal: created, sent, in_progress, submitted, cim_ready, listing_approved,
# launched. Figures are annual USD; the last year is the trailing twelve months shown as the current year.
DEALS = [
    {
        'stage': 'launched', 'broker': 'daniel.reyes', 'brand': 'Website Closers',
        'companyName': 'Cedar Ridge Pet Wellness', 'businessType': 'E-commerce', 'website': 'cedarridgepet.example.com',
        'sellerName': 'Laura Whitfield', 'sellerEmail': 'laura@cedarridgepet.example.com',
        'askingPrice': '2450000', 'earnings': '612000', 'founded': 2016, 'state': 'Colorado', 'city': 'Boulder',
        'description': 'Direct-to-consumer brand selling veterinarian-formulated supplements, dental chews and '
                       'grooming products for dogs and cats through its own Shopify store and Amazon.',
        'years': [(2023, 2_380_000, 0.61, 498_000), (2024, 2_690_000, 0.62, 566_000), (2025, 2_940_000, 0.63, 612_000)],
        'profile': {'aov': '$64', 'repeat': '41%', 'products': '38 SKUs across 4 product lines', 'hours': '15',
                    'staff': 'two full-time customer service reps and a part-time operations manager',
                    'platform': 'Shopify Plus with Klaviyo, Recharge and ShipStation',
                    'channels': '62% own website, 31% Amazon, 7% Chewy marketplace',
                    'top': 'Hip & Joint Soft Chews (34% of sales) and Daily Probiotic Powder (19%)',
                    'sourcing': 'a cGMP-certified contract manufacturer in Utah',
                    'fulfilment': 'a 3PL in Denver plus Fulfilled by Amazon',
                    'marketing': 'Meta and Google ads, a 48,000-subscriber email list and a vet referral program',
                    'growth': 'wholesale to independent pet stores, a cat-specific line and subscription upsells',
                    'reason': 'I want to focus on the veterinary clinic I co-own',
                    'customer': 'pet owners aged 30-55, mostly women, with a lifetime value of about $310'},
        'listing': {
            'websiteTitle': 'Vet-Formulated Pet Supplement Brand Since 2016 | 41% Repeat Customers | Amazon & Shopify',
            'bbsTitle': 'Vet-Formulated Pet Supplement Brand | 41% Repeat Customers',
            'bbsSubtitle': '$64 AOV | Subscription Revenue | 3PL Fulfilment',
            'marketplace': 'This veterinarian-formulated pet supplement brand has sold joint, digestive and dental '
                           'products to dog and cat owners since 2016, with 41% of customers ordering again.\n\n'
                           'Sales run through its own Shopify Plus store and Amazon, a third-party warehouse ships '
                           'every order, and the owner spends about fifteen hours a week on the business.',
            'overview': {
                'businessModel': 'A direct-to-consumer brand of veterinarian-formulated supplements and grooming products '
                                 'for pets, sold on its own store and on Amazon.',
                'sbaFinancing': 'Pre-qualified for SBA financing subject to lender review.',
                'digitalMarketing': 'Paid social, Google Shopping and a large email list drive new and returning customers.',
                'operations': 'A contract manufacturer produces every product and a 3PL ships orders; two support '
                              'reps handle customer service.',
                'growthOpportunities': 'Wholesale to independent pet stores, a cat-specific line and more subscriptions.',
                'brokerTakeaways': 'Loyal repeat buyers, clean books and an owner role that a new buyer can take over quickly.',
                'summary': 'An established pet wellness brand with recurring customers and clear room to grow.',
            },
        },
    },
    {
        'stage': 'listing_approved', 'broker': 'olivia.grant', 'brand': 'Website Closers',
        'companyName': 'Brightline Payroll Software', 'businessType': 'SaaS', 'website': 'brightlinepayroll.example.com',
        'sellerName': 'Kevin Osei', 'sellerEmail': 'kevin@brightlinepayroll.example.com',
        'askingPrice': '3900000', 'earnings': '870000', 'founded': 2018, 'state': 'Texas', 'city': 'Austin',
        'description': 'Cloud payroll and time-tracking software for restaurants and small hospitality groups, sold '
                       'on monthly subscriptions with integrations for the leading point-of-sale systems.',
        'years': [(2023, 1_640_000, 0.82, 610_000), (2024, 1_910_000, 0.83, 742_000), (2025, 2_180_000, 0.84, 870_000)],
        'profile': {'aov': '$189 average monthly subscription', 'repeat': '96% annual customer retention',
                    'products': 'three subscription tiers plus a time-clock add-on', 'hours': '20',
                    'staff': 'four developers (contract), two support specialists and an onboarding lead',
                    'platform': 'AWS with a React front end and a Python back end; Stripe for billing',
                    'channels': '78% direct sign-ups, 22% through point-of-sale partner referrals',
                    'top': 'the Pro tier (58% of recurring revenue)',
                    'sourcing': 'software developed in-house; no physical products',
                    'fulfilment': 'self-serve onboarding with a guided setup call',
                    'marketing': 'Google search ads, partner referrals from two POS vendors and industry webinars',
                    'growth': 'a tips-distribution module, expansion to retail shops and an annual-plan discount',
                    'reason': 'I am starting a new venture outside the payroll space',
                    'customer': 'independent restaurants with 10-60 staff; lifetime value of about $9,800'},
        'listing': {
            'websiteTitle': 'Restaurant Payroll SaaS Since 2018 | 96% Customer Retention | POS Partner Integrations',
            'bbsTitle': 'Restaurant Payroll SaaS | 96% Customer Retention',
            'bbsSubtitle': 'Recurring Revenue | POS Integrations | Remote Team',
            'marketplace': 'This cloud payroll and time-tracking platform has served independent restaurants since '
                           '2018, keeping 96% of its customers each year on monthly subscriptions.\n\n'
                           'Integrations with leading point-of-sale systems bring in partner referrals, a remote '
                           'team handles development and support, and the owner works about twenty hours a week.',
            'overview': {
                'businessModel': 'Subscription software that runs payroll, tips and time tracking for restaurants.',
                'sbaFinancing': 'Expected to qualify for SBA financing subject to lender review.',
                'digitalMarketing': 'Search ads, POS partner referrals and webinars bring in new accounts.',
                'operations': 'Hosted on AWS; contract developers and two support specialists run day-to-day work.',
                'growthOpportunities': 'A tips-distribution module, retail customers and annual plans.',
                'brokerTakeaways': 'High retention, predictable recurring revenue and a documented product roadmap.',
                'summary': 'A sticky vertical SaaS business with strong retention and room to expand.',
            },
        },
    },
    {
        'stage': 'cim_ready', 'broker': 'marcus.bell', 'brand': 'SellerForce',
        'companyName': 'Harborview Digital Marketing', 'businessType': 'Agency', 'website': 'harborviewdigital.example.com',
        'sellerName': 'Rachel Moreno', 'sellerEmail': 'rachel@harborviewdigital.example.com',
        'askingPrice': '1650000', 'earnings': '455000', 'founded': 2014, 'state': 'Florida', 'city': 'Tampa',
        'description': 'Performance marketing agency managing paid search, paid social and SEO retainers for '
                       'home-services companies such as roofers, HVAC contractors and plumbers.',
        'years': [(2023, 1_420_000, 0.55, 388_000), (2024, 1_530_000, 0.56, 421_000), (2025, 1_610_000, 0.57, 455_000)],
        'profile': {'aov': '$4,200 average monthly retainer', 'repeat': '88% client retention over 12 months',
                    'products': 'paid search, paid social, SEO and landing-page retainers', 'hours': '25',
                    'staff': 'six full-time account managers and specialists, plus two contract designers',
                    'platform': 'Google Ads, Meta Ads Manager, HubSpot and Looker Studio dashboards',
                    'channels': '100% retainer clients; 64% from referrals',
                    'top': 'the 12 largest retainers (41% of revenue); no client above 9%',
                    'sourcing': 'services delivered in-house', 'fulfilment': 'monthly reporting calls per client',
                    'marketing': 'referrals, case studies and a home-services podcast',
                    'growth': 'adding solar installers, launching a call-tracking product and raising retainer minimums',
                    'reason': 'my family is relocating overseas next year',
                    'customer': 'home-services firms with $2-20M revenue; average client tenure of 3.4 years'},
    },
    {
        'stage': 'submitted', 'broker': 'hannah.kowalski', 'brand': 'DealPipe',
        'companyName': 'Summit Trail Outfitters', 'businessType': 'Amazon', 'website': 'summittrail.example.com',
        'sellerName': 'Ethan Brooks', 'sellerEmail': 'ethan@summittrail.example.com',
        'askingPrice': '1200000', 'earnings': '338000', 'founded': 2019, 'state': 'Oregon', 'city': 'Bend',
        'description': 'Amazon-first brand of lightweight hiking and camping accessories, including trekking poles, '
                       'camp cookware and packable rain gear, with a small Shopify store.',
        'years': [(2023, 1_510_000, 0.44, 281_000), (2024, 1_720_000, 0.45, 312_000), (2025, 1_860_000, 0.46, 338_000)],
        'profile': {'aov': '$47', 'repeat': '18%', 'products': '52 SKUs', 'hours': '18',
                    'staff': 'one full-time virtual assistant and a freelance PPC manager',
                    'platform': 'Amazon Seller Central, Helium 10 and Shopify',
                    'channels': '88% Amazon, 12% own website', 'top': 'carbon trekking poles (27% of sales)',
                    'sourcing': 'two factories in China under private label', 'fulfilment': 'Fulfilled by Amazon',
                    'marketing': 'Amazon PPC with a 4.1 ROAS, plus outdoor influencer partnerships',
                    'growth': 'Walmart Marketplace, European Amazon stores and a winter product line',
                    'reason': 'I want to buy a larger manufacturing business',
                    'customer': 'weekend hikers aged 25-45; average rating of 4.6 stars'},
    },
    {
        'stage': 'in_progress', 'broker': 'jamal.wright', 'brand': 'DealPipe',
        'companyName': 'Northstar Industrial Fasteners', 'businessType': 'Wholesale', 'website': 'northstarfasteners.example.com',
        'sellerName': 'Gregory Hale', 'sellerEmail': 'greg@northstarfasteners.example.com',
        'askingPrice': '2800000', 'earnings': '690000', 'founded': 2009, 'state': 'Ohio', 'city': 'Columbus',
        'description': 'B2B distributor of specialty fasteners and anchoring hardware selling to contractors and '
                       'maintenance teams through an online catalog and inside sales.',
        'years': [(2023, 4_100_000, 0.31, 602_000), (2024, 4_350_000, 0.32, 655_000), (2025, 4_520_000, 0.32, 690_000)],
        'profile': {'aov': '$640 average order', 'repeat': '85% of accounts', 'hours': '30',
                    'products': 'about 6,000 SKUs in stock', 'top': 'concrete anchors and stainless fasteners (46% of sales)',
                    'staff': 'nine full-time employees: four in the warehouse, three in inside sales and two in admin',
                    'platform': 'BigCommerce B2B, NetSuite ERP and HubSpot CRM',
                    'channels': '58% online catalog, 42% inside sales by phone and email',
                    'sourcing': 'twelve US and Taiwanese manufacturers', 'fulfilment': 'our own 18,000 sq ft warehouse in Columbus',
                    'marketing': 'Google Shopping, trade-show presence and a monthly email to contractor accounts',
                    'growth': 'adding a second warehouse in the Southeast and a punch-out catalog for large facilities teams',
                    'reason': 'I am retiring after 17 years', 'customer': 'commercial contractors and facility maintenance teams'},
    },
    {
        'stage': 'sent', 'broker': 'daniel.reyes', 'brand': 'Website Closers',
        'companyName': 'Blue Fern Home Goods', 'businessType': 'E-commerce', 'website': 'bluefernhome.example.com',
        'sellerName': 'Sophie Tran', 'sellerEmail': 'sophie@bluefernhome.example.com',
        'askingPrice': '980000', 'earnings': '245000', 'founded': 2020, 'state': 'California', 'city': 'San Diego',
        'description': 'Online store for sustainable kitchen and home products such as beeswax wraps, bamboo '
                       'utensils and refillable cleaning kits.',
        'years': [], 'profile': {},
    },
    {
        'stage': 'created', 'broker': 'marcus.bell', 'brand': 'SellerForce',
        'companyName': 'Lakeside Learning Academy', 'businessType': 'Services', 'website': 'lakesidelearning.example.com',
        'sellerName': 'Angela Price', 'sellerEmail': 'angela@lakesidelearning.example.com',
        'askingPrice': '760000', 'earnings': '210000', 'founded': 2015, 'state': 'Minnesota', 'city': 'Minneapolis',
        'description': 'Online tutoring company offering live small-group math and reading classes for students in '
                       'grades 3-8, with a library of recorded lessons.',
        'years': [], 'profile': {},
    },
]
ORDER = ['created', 'sent', 'in_progress', 'submitted', 'cim_ready', 'listing_approved', 'launched']


def reached(deal, stage):
    return ORDER.index(deal['stage']) >= ORDER.index(stage)


# Answers by business type. {placeholders} come from the deal and its profile; a profile key overrides a default.
COMMON = {
    'entity': '{company} LLC, {city}, {state}.',
    'owners': '{seller} owns 100% of the company; there are no other shareholders.',
    'founder': 'Yes, I founded the business in {founded} and still own all of it.',
    'reason': 'I am selling because {reason}. The business is healthy and I will support the transition.',
    'age': '{age} years (founded in {founded}).',
    'overview': '{description}',
    'office': 'The team works remotely; the registered office is in {city}, {state}.',
    'countries': 'We focus on the United States; a small share of orders ships to Canada.',
    'top': 'Our best sellers are {top}.',
    'aov': '{aov}.',
    'seasonality': 'Mild seasonality: Q4 is about 30% of annual sales and July-August are the slowest months.',
    'catalog': '{products_cap}.',
    'working_capital': 'About ${working_capital:,.0f} to cover inventory and roughly one month of operating costs.',
    'growth': 'The clearest opportunities are {growth}.',
    'projections': 'No formal long-term projection; we budget annually and plan for about 8-10% growth next year.',
    'suppliers15': 'No supplier accounts for more than 15% of purchases.',
    'customers15': 'No customer accounts for more than 15% of sales.',
    'noncompete': 'No issues; I am happy to sign a standard five-year non-compete.',
    'customer': '{customer_cap}.',
    'hours': 'About {hours} hours a week.',
    'staff': 'We have {staff}.',
    'channels': 'Channel mix: {channels}.',
    'repeat': '{repeat} of customers order again.',
    'ip': 'A registered US trademark for the brand name, the domain and all content, designs and customer data.',
    'marketing': 'We use {marketing}.',
    'keep_marketing': 'I would push harder on {growth}.',
    'blog': 'Yes, an on-site blog with two articles a month, written by a freelance writer and reviewed by me.',
    'platform': '{platform}.',
    'vendors': 'Standard month-to-month agreements with our hosting, email and software vendors; all are assignable.',
    'skills': 'No special skills; written procedures cover every recurring task and I will train the buyer for 60 days.',
    'security': 'Two-factor login on every account, a password manager for the team, daily backups and PCI-compliant payments.',
    'invest': 'I would invest first in {growth}.',
    'white_label': 'No white-label services; everything is sold under our own brand.',
    'sourcing': 'Products come from {sourcing}.',
    'fulfilment': 'Orders are fulfilled by {fulfilment}.',
}
KIND = {
    'product': {
        'competitors': 'Two national brands and one fast-growing marketplace seller; we compete on quality, reviews and customer service.',
        'market': 'A growing category where online share keeps rising; demand is steady across the year with a Q4 peak.',
        'tasks': 'Approving purchase orders, managing supplier relationships, reviewing ad spend and weekly KPIs.',
        'management': 'No formal management team; the operations lead and I make day-to-day decisions.',
        'cs_volume': 'About 20-30 contacts a day, mostly email and chat.',
        'cs_process': 'A Gorgias inbox with saved replies; every message is answered within four business hours and refunds over $100 come to me.',
        'daily': 'Orders sync automatically to the warehouse; the team answers support, checks stock levels and reviews ads each morning.',
        'contractors': 'A freelance bookkeeper and an outside PPC specialist, both on monthly agreements.',
        'churn': 'Not a subscription business; {repeat} of customers place a second order within 12 months.',
        'moat': 'A strong review base, proprietary product designs, and supplier relationships built over several years.',
        'reviews': 'Average rating of 4.6 stars across more than 3,000 reviews.',
        'recurring': 'About 15% of revenue comes from subscribe-and-save orders.',
        'ltv': 'About $140 over three years.', 'cac': 'About $28 blended across paid channels.',
        'traffic': 'About 85,000 monthly sessions, 55% from organic search and email.',
        'roas': 'Meta 2.8x, Google Shopping 4.2x, Amazon PPC 4.1x.',
        'social': 'About 22,000 followers across Instagram and Facebook, posting four times a week.',
        'email_list': 'About 48,000 subscribers.',
        'seo': 'Monthly blog content and product-page optimisation by a freelance SEO specialist.',
        'agencies': 'No agency; a freelance PPC specialist manages paid ads on a monthly fee.',
        'webdev': 'Built on Shopify by a freelance developer who still maintains it on an hourly basis.',
        'recent_dev': 'A site redesign in 2025 lifted conversion by about 12%; no major work is in progress.',
        'contracts': 'Purchase-order based supplier relationships with signed NDAs; no minimum commitments and everything is assignable.',
        'edge': 'Better materials and design than the big brands at a fair price, backed by thousands of honest reviews.',
        'metrics': 'Contribution margin after ads (about 28%), blended ROAS (about 3.4x) and in-stock rate on top SKUs (98%).',
        'relationships': 'The two main suppliers and the 3PL; both have worked with us for years and will stay on.',
        'else': 'Books are reconciled monthly by a bookkeeper, and every process is documented for the buyer.',
        'exclusive': 'Yes, every formula and design is our own and is made only for us by {sourcing}.',
        'mfr_terms': 'Net-30 payment terms and a 12-month price lock on our top products; no minimum purchase commitment.',
        'own_brand': 'All products are sold under the {brand} brand.',
        'stock_model': 'We stock 100% of inventory; nothing is drop-shipped.',
        'proprietary': 'Our own product formulas and designs, documented launch and reorder processes, and a customer database built since {founded}.',
        'proprietary_products': 'Yes, all of our formulas and designs are our own, and the buyer receives every specification.',
        'value_drivers': '{repeat} repeat customers, a strong review base, our own product designs, a documented operation and room to grow.',
        'brands_count': 'One brand.', 'all_own_brand': 'Yes, every product is sold under our own brand.',
        'third_party': 'Yes, all orders ship from {fulfilment}.',
        'inv_levels': 'About ten weeks of stock, roughly ${inventory:,.0f} at cost.',
        'warehouse_size': 'We do not lease a warehouse; the 3PL stores everything.',
        'inv_turn': 'About 4.5 turns a year.',
        'inv_orders': 'We reorder top products every six to eight weeks on net-30 terms.',
        'inv_software': 'Inventory is tracked in Shopify and the 3PL portal, with a weekly reorder sheet.',
        'packaging': 'Branded mailer boxes and padded envelopes supplied to the 3PL, which packs every order.',
        'relocate': 'No office or warehouse is needed; the business runs from a home office.',
        'supply_chain': 'Products are made by {sourcing}, shipped by freight to {fulfilment}, and sent to customers by UPS and USPS within one business day.',
        'other_contracts': 'Only the 3PL agreement (month-to-month) and standard software subscriptions.',
        'influencers': 'We send free product to about 20 micro-influencers a quarter and pay a flat fee for a few dedicated posts; about 5% of sales.',
        'affiliates': 'A small affiliate program at a 10% commission; about 4% of sales.',
        'ppc_mix': 'About 45% of sales come from paid ads and 55% from organic search, email and repeat customers.',
        'retail': 'No retail sales today; independent stores are a growth opportunity.',
    },
    'SaaS': {
        'countries': 'Customers are in the United States; the product supports US payroll rules only.',
        'aov': '{aov}.',
        'seasonality': 'Little seasonality; sign-ups dip slightly in December and peak in January and March.',
        'competitors': 'Two large horizontal payroll providers and one restaurant-focused startup; we win on POS integrations and support.',
        'market': 'Independent restaurants are moving payroll and scheduling to the cloud; tip-reporting rules keep the problem hard to solve.',
        'suppliers15': 'AWS is our largest vendor (about 18% of costs); it could be replaced by any major cloud provider.',
        'tasks': 'Product roadmap, partner relationships with the POS vendors and reviewing support escalations.',
        'management': 'The onboarding lead runs support and customer success; a lead contract developer runs engineering.',
        'cs_volume': 'About 35 tickets a day by email and in-app chat.',
        'cs_process': 'A Help Scout inbox and a knowledge base; first response is under two hours and payroll-day issues are prioritised.',
        'daily': 'Support answers tickets, the onboarding lead runs setup calls, and developers ship from a two-week sprint plan.',
        'contractors': 'Four contract developers on monthly agreements and a freelance content writer.',
        'churn': '{repeat}; monthly logo churn is about 0.9%.',
        'moat': 'Deep integrations with two POS systems, tip-pooling logic built over six years, and payroll data that customers rarely move.',
        'reviews': '4.7 stars on Capterra and 4.6 on G2.',
        'recurring': 'About 97% of revenue is recurring subscriptions; the rest is one-time setup fees.',
        'ltv': 'About $9,800.', 'cac': 'About $640 blended.',
        'traffic': 'About 24,000 monthly visitors, half from organic search.',
        'roas': 'Google search ads return about 3.1x in first-year revenue.',
        'social': 'A small LinkedIn presence (about 3,500 followers); social is not a major channel.',
        'email_list': 'About 11,000 contacts, mostly restaurant owners and managers.',
        'seo': 'Content on restaurant payroll and tip compliance; we rank on page one for 40 target terms.',
        'agencies': 'No agency; ads are managed in-house with a freelance specialist.',
        'webdev': 'The marketing site runs on Webflow; the app is built and maintained by our contract developers.',
        'recent_dev': 'A new tips-distribution module is in beta with 30 customers.',
        'contracts': 'Month-to-month subscriptions billed by card through Stripe; about 31% of accounts are on annual plans.',
        'edge': 'Built only for restaurants: tip pooling, split shifts and POS sync work out of the box.',
        'metrics': 'MRR (about $182,000), net revenue retention (104%) and support first-response time (under two hours).',
        'relationships': 'The two POS integration partners, which refer about a fifth of new accounts.',
        'else': 'The codebase is documented, with automated tests and a staging environment; I will stay on for 90 days.',
        'white_label': 'No white-label services.',
        'top': 'Our largest revenue source is {top}.',
        'tenure': 'Most accounts are month-to-month; the average customer has stayed about 4.5 years.',
        'working_capital': 'About ${working_capital:,.0f}, roughly one month of payroll and hosting costs; there is no inventory.',
    },
    'Agency': {
        'countries': 'US-focused; all clients are in the United States.',
        'seasonality': 'Mild: home-services clients spend more in spring and summer, so Q2-Q3 revenue is about 10% higher.',
        'competitors': 'Two national home-services agencies and several local freelancers; we win on specialisation and reporting.',
        'market': 'Home-services firms keep moving budget to digital; rising lead costs reward specialised agencies.',
        'tasks': 'Sales calls with new prospects, managing the largest accounts and approving campaign strategy.',
        'management': 'Yes: a director of client services and a head of paid media run day-to-day delivery.',
        'cs_volume': 'About 15 client emails a day plus scheduled calls.',
        'cs_process': 'Each client has a dedicated account manager; questions are answered the same business day and issues go to the director.',
        'daily': 'Account managers run campaigns and reporting; the director reviews performance weekly and I handle sales and key accounts.',
        'contractors': 'Two contract designers and a freelance copywriter on monthly agreements.',
        'churn': '{repeat}; average client tenure is 3.4 years.',
        'moat': 'Home-services specialisation, case studies with measurable results and long client relationships.',
        'reviews': '4.9 stars on Google from 85 client reviews.',
        'recurring': 'About 92% of revenue is recurring monthly retainers; the rest is one-time website projects.',
        'ltv': 'About $170,000 per client.', 'cac': 'About $3,500 per new client.',
        'traffic': 'About 9,000 monthly visitors.', 'roas': 'Clients average 5-7x return on ad spend in booked jobs.',
        'social': 'A weekly home-services marketing podcast and an active LinkedIn presence.',
        'email_list': 'About 6,500 contractors and prospects.',
        'seo': 'Case-study and service pages ranking for home-services marketing terms.',
        'agencies': 'None; all work is delivered in-house.',
        'webdev': 'Built on WordPress by our own team, which also maintains it.',
        'recent_dev': 'A call-tracking reporting product is in development for launch next quarter.',
        'contracts': 'Monthly retainers with 6- or 12-month initial terms, billed in advance by ACH on the 1st.',
        'edge': 'We only serve home-services firms, so every campaign starts from proven playbooks and benchmarks.',
        'metrics': 'Client retention (88%), revenue per employee (about $200,000) and gross margin per account (about 57%).',
        'relationships': 'The 12 largest clients and the Google Partner status; the account managers will stay on.',
        'else': 'Delivery does not depend on me; the management team already runs client work.',
        'starter': 'Google Ads management is the usual entry point; about 60% of those clients add SEO within a year.',
        'funnel': 'Referrals from clients, our podcast and case-study pages; a free ads audit converts about 30% of calls.',
        'awards': 'Google Premier Partner since 2019 and two regional marketing awards.',
        'account_mgmt': 'A dedicated account manager per client, a weekly email update and a monthly reporting call.',
        'new_clients': 'Typically 14 to 18 new retainers a year.', 'tenure': 'About 3.4 years.',
        'revenue_mix': 'Paid search 48%, paid social 22%, SEO 21%, websites and landing pages 9%.',
        'receivables': 'Retainers are billed in advance by ACH; receivables over 30 days are under 2% of revenue.',
        'reporting': 'Live Looker Studio dashboards plus a monthly call reviewing leads, cost per lead and booked jobs.',
        'analytics': 'Google Analytics 4, Looker Studio and CallRail.',
        'top': 'Our largest revenue sources are {top}.',
        'working_capital': 'About ${working_capital:,.0f}, roughly one month of payroll; there is no inventory.',
    },
    'Wholesale': {
        'competitors': 'Two national industrial distributors and several regional suppliers; we win on stock depth and same-day shipping.',
        'market': 'Steady demand from construction and facility maintenance; customers keep moving purchasing online.',
        'tasks': 'Supplier negotiations, key-account relationships and approving large quotes.',
        'management': 'A warehouse manager and an inside-sales lead run daily operations.',
        'cs_volume': 'About 60 calls and emails a day, mostly quotes and order status.',
        'cs_process': 'Inside sales handles calls and email through the CRM; quotes go out the same day.',
        'daily': 'Orders are picked and shipped the same day from our warehouse; inside sales handles quotes and reorders.',
        'contractors': 'An outside bookkeeper and an IT support company.',
        'churn': 'About 85% of accounts that bought last year bought again this year.',
        'moat': 'Exclusive regional distribution for two specialty brands and a 6,000-SKU in-stock catalog.',
        'reviews': '4.7 stars on Google from 140 reviews.',
        'recurring': 'About 70% of sales come from repeat contractor accounts.',
        'ltv': 'About $38,000 per contractor account.', 'cac': 'About $400 per new account.',
        'traffic': 'About 30,000 monthly visitors to the online catalog.', 'roas': 'Google Shopping returns about 5x.',
        'social': 'Minimal; LinkedIn only.', 'email_list': 'About 9,000 B2B contacts.',
        'seo': 'Product-page SEO for part numbers.', 'agencies': 'None.',
        'webdev': 'A BigCommerce B2B site maintained by an outside developer.',
        'recent_dev': 'An ERP integration for real-time stock levels was finished in 2025.',
        'contracts': 'Distribution agreements with two brands and net-30 terms with key suppliers; all assignable.',
        'edge': 'Same-day shipping on 6,000 in-stock SKUs and technical staff who know the products.',
        'metrics': 'Gross margin (32%), fill rate (97%) and days sales outstanding (34).',
        'relationships': 'The two exclusive brands and the top 20 contractor accounts.',
        'else': 'The warehouse lease runs to 2029 and can be assigned to a buyer.',
        'exclusive': 'About 15% of sales are private-label anchors made for us by a Taiwanese manufacturer; the rest are national brands.',
        'own_brand': 'Yes: our Northstar Pro line of anchors (about 15% of sales); everything else is national brands we distribute.',
        'stock_model': 'We stock 100% of what we sell in our own warehouse.',
        'dtc_mix': 'Almost all sales are B2B; walk-in and small online retail orders are under 5%.',
        'wholesale_count': 'About 1,400 active accounts, 220 of which order every month.',
        'wholesale_growth': 'Yes, about 4% a year, driven by online reordering and new facility-maintenance accounts.',
        'manufacture': 'No; we distribute, and our private-label anchors are made by a contract manufacturer.',
        'third_party': 'No; everything ships from our own warehouse by UPS, LTL freight or our delivery van.',
        'inv_levels': 'About $1.1 million at cost, fairly steady through the year.',
        'inv_turn': 'About 2.8 turns a year.',
        'warehouse_size': 'Our current 18,000 sq ft warehouse has room for about 20% more stock; a buyer would need at least 15,000 sq ft.',
        'inv_orders': 'Weekly reorders from domestic suppliers on net-30 terms; quarterly container orders from Taiwan with 30% deposit.',
        'inv_software': 'NetSuite for inventory, purchasing and reorder points, with barcode scanning in the warehouse.',
        'packaging': 'Corrugated boxes, poly bags and pallets for freight orders; supplies are bought monthly.',
        'relocate': 'At least 15,000 sq ft of warehouse with a loading dock and a small office.',
        'working_capital': 'About ${working_capital:,.0f} on top of the inventory included in the sale, to cover receivables.',
    },
}
KIND['E-commerce'] = KIND['Amazon'] = KIND['Services'] = KIND['product']
AMAZON = {
    'selection': 'We pick products from customer reviews, Helium 10 demand data and gaps in competitor listings; each launch needs a 35% margin after Amazon fees.',
    'own_brand': 'All products are sold under the {brand} brand, registered with Amazon Brand Registry.',
    'exclusive': 'Yes, every product uses our own designs and molds and is made only for us.',
    'stock_model': 'We stock 100% of inventory; nothing is drop-shipped.',
    'qa': 'A third-party inspection firm checks every production run at the factory before it ships; the defect rate is under 1%.',
    'inv_levels': 'About ten weeks of stock, roughly $180,000 at cost.',
    'inv_turn': 'About 4.5 turns a year.',
    'inv_orders': 'We reorder each top product every six to eight weeks; factories take a 30% deposit and 70% before shipping.',
    'lead_time': 'About 75 days from purchase order to Amazon check-in, including 35 days of sea freight.',
    'inv_software': 'Inventory planning in SoStocked, with Helium 10 for keyword and sales data.',
    'packaging': 'Custom printed retail boxes from the factory with FBA labels applied before shipping.',
    'relocate': 'No office or warehouse is needed; the business runs from a home office.',
    'seller_central': 'Seller Central (third-party seller), US marketplace.',
    'seller_rating': '100% positive feedback over the last 12 months; account health is green.',
    'best_seller': 'Yes, the carbon trekking poles have held the #1 Best Seller badge in their category for most of the past year.',
    'prime': 'Yes, every SKU is Prime-eligible through FBA.',
    'in_dev': 'Two products have approved samples (an ultralight camp chair and a packable blanket); tooling is paid and conveys at closing.',
    'suppliers15': 'Yes: our main factory supplies about 60% of products; a second factory is qualified for every top seller.',
    'brands_count': 'One brand.', 'all_own_brand': 'Yes, every product is sold under our own brand.',
}
ASSETS = {'SaaS': 'the codebase, the AWS and Stripe accounts, and the brand trademark',
          'Agency': 'client contracts, the HubSpot CRM and all reporting templates',
          'Wholesale': 'the online catalog, customer accounts, supplier agreements and warehouse inventory'}
# Ordered: the first pattern found in the question wins, so specific phrases come before general words.
TOPICS = [
    (('name and address',), 'entity'), (('how many skus', 'how many services', 'how many products', 'skus do you offer'), 'catalog'),
    (('domains', 'assets'), 'assets'), (('contacts per day', 'sometimes zero'), 'cs_volume'), (('sets your',), 'edge'),
    (('products/services offered',), 'overview'), (('special terms with the manufacturers',), 'mfr_terms'),
    (('proprietary products',), 'proprietary_products'), (('proprietary systems', 'proprietary element'), 'proprietary'),
    (('top 5 value',), 'value_drivers'), (('content development, fulfillment',), 'contractors'),
    (('supply chain',), 'supply_chain'), (('active contracts with any other',), 'other_contracts'),
    (('influencers',), 'influencers'), (('affiliate marketing',), 'affiliates'), (('ppc and organic',), 'ppc_mix'),
    (('marketing tactics do you currently',), 'marketing'), (('percentage of orders are repeat',), 'repeat'),
    (('visitor metric',), 'traffic'), (('sell on amazon or any other', 'if you sell product on amazon'), 'channels'),
    (('retail sales',), 'retail'), (('design & development of websites',), 'webdev'),
    (('hours per week',), 'hours'), (('primary tasks',), 'tasks'), (('management team',), 'management'),
    (('original founders', 'original owner'), 'founder'), (('owners', 'shareholders', 'business owner'), 'owners'),
    (('why are you selling', 'purpose for exiting', 'purpose for why', 'reason for selling'), 'reason'),
    (('age of business',), 'age'), (('office location',), 'office'),
    (('global services', 'countries that you sell'), 'countries'),
    (('choose what products',), 'selection'), (('own brand',), 'own_brand'), (('manufactured specifically',), 'exclusive'),
    (('sourced',), 'sourcing'), (('white label',), 'white_label'),
    (('starter service',), 'starter'), (('lead funnel',), 'funnel'), (('awards',), 'awards'),
    (('account or project management',), 'account_mgmt'), (('new clients',), 'new_clients'),
    (('average client length', 'average lengths of times'), 'tenure'), (('revenue mix',), 'revenue_mix'),
    (('paid by clients', 'receivables'), 'receivables'), (('metrics and updates',), 'reporting'),
    (('analytics tool',), 'analytics'), (('recurring revenue vs', 'ongoing services, or one time'), 'recurring'),
    (('top selling', 'top 3 by revenue', 'largest revenue sources'), 'top'),
    (('stock, drop ship',), 'stock_model'), (('fulfillment by amazon',), 'fulfilment'), (('quality assurance',), 'qa'),
    (('average order value', 'average contract size'), 'aov'), (('seasonality',), 'seasonality'),
    (('working capital',), 'working_capital'), (('sales mix between',), 'dtc_mix'), (('wholesale customers',), 'wholesale_count'),
    (('wholesale channel growing',), 'wholesale_growth'), (('manufacture your own',), 'manufacture'),
    (('third party fulfillment',), 'third_party'), (('level of inventory',), 'inv_levels'), (('square footage',), 'warehouse_size'),
    (('projected finances',), 'projections'), (('suppliers comprise',), 'suppliers15'), (('customers comprise',), 'customers15'),
    (('competitors',), 'competitors'), (('non-compete',), 'noncompete'), (('typical customer',), 'customer'),
    (('markets in which',), 'market'), (('amazon platform as well', 'sales channel mix'), 'channels'),
    (('repeat order',), 'repeat'), (('churn',), 'churn'),
    (('intellectual property',), 'ip'), (('defensive moats',), 'moat'), (('product reviews', 'star ratings'), 'reviews'),
    (('subscribe & save', 'subscription model', 'annual recurring'), 'recurring'), (('lifetime value',), 'ltv'),
    (('acquisition cost',), 'cac'), (('traffic', 'visitor level'), 'traffic'), (('roas',), 'roas'),
    (('number of in-house brands',), 'brands_count'), (('company owned brand',), 'all_own_brand'),
    (('followers', 'social media', 'podcasts'), 'social'), (('email database',), 'email_list'), (('seo plan',), 'seo'),
    (('employees',), 'staff'), (('contacts per day',), 'cs_volume'), (('customer support',), 'cs_process'),
    (('daily operations',), 'daily'), (('third contractors',), 'contractors'), (('own warehouse',), 'fulfilment'),
    (('average levels of inventory',), 'inv_levels'), (('inventory turn',), 'inv_turn'), (('inventory orders',), 'inv_orders'),
    (('lead time',), 'lead_time'), (('managing inventory',), 'inv_software'), (('packaging',), 'packaging'),
    (('relocated',), 'relocate'), (('billed', 'contracts with your product suppliers'), 'contracts'),
    (('lead generation',), 'marketing'), (('advertising agencies', 'arrangements with advertising'), 'agencies'),
    (('if you were to keep', 'focus on if you were'), 'keep_marketing'), (('marketing strategy',), 'marketing'),
    (('seller central',), 'seller_central'), (('blog',), 'blog'),
    (('developed the website', 'developed your website'), 'webdev'),
    (('recent development',), 'recent_dev'), (('special skills',), 'skills'), (('security',), 'security'),
    (('it vendor',), 'vendors'), (('technolog', 'software used', 'systems'), 'platform'),
    (('seller rating',), 'seller_rating'), (('best seller',), 'best_seller'), (('prime',), 'prime'),
    (('in development',), 'in_dev'), (('sets your',), 'edge'), (('three metrics',), 'metrics'),
    (('relationships would a buyer',), 'relationships'), (('invest in first',), 'invest'),
    (('growth opportunities', 'scale opportunities', 'greatest opportunities', 'additional services'), 'growth'),
    (('products and/or services', 'overview of your business', 'services you provide', 'products you sell'), 'overview'),
    (('anything else', 'additional information', 'left out', 'what else'), 'else'),
]


def facts(deal):
    d, f = deal, deal['profile']
    kind = d['businessType']
    text = {**COMMON, **KIND.get(kind, KIND['product']), **(AMAZON if kind == 'Amazon' else {})}
    text['assets'] = f"{d['website']}, " + ASSETS.get(
        kind, 'the online store, the marketplace seller accounts, social accounts and the brand trademark') + '.'
    last = d['years'][-1][1] if d['years'] else int(d['earnings']) * 4
    ctx = {
        'company': d['companyName'], 'seller': d['sellerName'], 'founded': d['founded'], 'state': d['state'],
        'city': d.get('city', d['state']), 'age': timezone.localdate().year - d['founded'], 'description': d['description'],
        'brand': d['companyName'].rsplit(' ', 1)[0], 'working_capital': round(last * 0.06, -3),
        'inventory': round(last * 0.07, -4),
        'reason': 'I want to start a new venture', 'aov': '', 'top': '', 'products': '', 'growth': '', 'repeat': '',
        'hours': '20', 'staff': 'a small team', 'channels': '', 'platform': '', 'marketing': '', 'sourcing': '',
        'fulfilment': '', 'customer': 'small businesses and consumers',
    }
    for key, value in f.items():
        if key in text and key not in ctx:
            text[key] = value  # the profile replaces a whole default answer
        else:
            ctx[key] = value
    ctx['customer_cap'] = ctx['customer'][:1].upper() + ctx['customer'][1:]
    ctx['products_cap'] = ctx['products'][:1].upper() + ctx['products'][1:]
    return text, ctx


def answer_for(prompt, deal):
    """A plausible seller answer for one interview question, built from the deal's fictional profile."""
    p = prompt.lower()
    text, ctx = facts(deal)
    for keys, topic in TOPICS:
        if any(k in p for k in keys) and topic in text:
            return text[topic].format(**ctx)
    return text['else'].format(**ctx)


def statement_csv(deal):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['Year', 'Revenue', 'COGS', 'Gross Profit', 'SDE', 'EBITDA'])
    for year, revenue, margin, sde in deal['years']:
        gross = round(revenue * margin)
        writer.writerow([year, revenue, revenue - gross, gross, sde, round(sde * 0.82)])
    return out.getvalue().encode()


class Command(BaseCommand):
    help = 'Create realistic, fictional demo users and deals in a database whose name contains "demo".'

    def add_arguments(self, parser):
        parser.add_argument('--password', required=True, help='One shared password for every demo account (min. 12).')
        parser.add_argument('--no-deals', action='store_true',
                            help='Accounts and brand settings only (the browser end-to-end test creates its own deal).')

    def handle(self, *args, password, no_deals=False, **options):
        name = connection.settings_dict['NAME']
        if 'demo' not in name:
            raise CommandError(f'Refusing to seed "{name}": the database name must contain "demo".')
        if len(password) < 12:
            raise CommandError('--password must be at least 12 characters')
        from deals.models import Deal

        if Deal.objects.exists():
            raise CommandError(f'"{name}" already has deals; drop and recreate it first.')
        with override_settings(ALLOWED_HOSTS=['*'], JOBS_INLINE=True, JOBS_INLINE_BACKGROUND=False, CIM_AUTODRAFT=False,
                               LISTING_AUTODRAFT=False,  # each deal's listing copy is set below, never AI-written
                               EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            self.brand_text()
            users = self.make_people(password)
            for deal in [] if no_deals else DEALS:
                self.make_deal(deal, users, password)
        self.write_accounts(password)
        self.stdout.write(self.style.SUCCESS(f'Demo data ready in "{name}".'))

    # ---- helpers ----------------------------------------------------------------------------------------------
    def brand_text(self):
        """Every CIM carries the brand's Important Notice and About Us text (owner console); a brand without them gets a
        generic demo wording, so the seeded CIMs can be approved. Text an owner already set is kept."""
        for org in Organization.objects.all():
            rules = dict(org.writing_rules or {})
            rules.setdefault('cimNotice', 'This memorandum is confidential. It is provided only to help a qualified buyer '
                                          'evaluate a possible purchase and may not be shared without written consent.')
            rules.setdefault('cimAbout', f'{org.name} is a business brokerage that represents owners of online and '
                                         'traditional companies.')
            if rules != (org.writing_rules or {}):
                org.writing_rules = rules
                org.save(update_fields=['writing_rules'])

    def make_people(self, password):
        users = {}
        for role, slug, email, full in PEOPLE:
            user = User(email=email, full_name=full, is_active=True)
            if role == 'owner':
                user.is_owner = user.is_staff = user.is_superuser = True
            user.set_password(password)
            user.save()
            if slug:
                org = Organization.objects.get(slug=slug)
                Membership.objects.create(user=user, organization=org, role=role)
                if role == 'admin':
                    org.email_recipients = {**(org.email_recipients or {}), 'admin': [email]}
                    org.save(update_fields=['email_recipients', 'updated_at'])
            users[email.split('@')[0]] = (user, email)
        # The owner (leadership) receives every brand's Listing Info for Admin with the admins (owner console field).
        owners = [email for role, _, email, _ in PEOPLE if role == 'owner']
        for org in Organization.objects.all():
            org.email_recipients = {**(org.email_recipients or {}), 'owner': owners}
            org.save(update_fields=['email_recipients', 'updated_at'])
        return users

    def client_for(self, email, password):
        client = Client()
        response = client.post('/api/auth/login', {'email': email, 'password': password}, content_type='application/json')
        if response.status_code != 200:
            raise CommandError(f'Login failed for {email}: {response.content[:200]}')
        return client

    def call(self, client, method, url, data=None, expect=(200, 201)):
        response = getattr(client, method)(url, data or {}, content_type='application/json')
        if response.status_code not in expect:
            raise CommandError(f'{method.upper()} {url} -> {response.status_code}: {response.content[:600]!r}')
        return response.json() if response.get('Content-Type', '').startswith('application/json') else None

    def make_deal(self, deal, users, password):
        _, email = users[deal['broker']]
        broker = self.client_for(email, password)
        body = {k: deal[k] for k in ('companyName', 'brand', 'sellerName', 'sellerEmail', 'businessType', 'description',
                                      'website', 'askingPrice', 'earnings')}
        body.update(openPrice=False, firstCall={
            'transcript': '', 'link': '', 'notes': '',
            'summary': f"First call with {deal['sellerName']}: {deal['description']} Founded {deal['founded']} in "
                       f"{deal['state']}. Seller asking about ${int(deal['askingPrice']):,}."})
        created = self.call(broker, 'post', '/api/deals', body)['deal']
        url = f"/api/deals/{created['_id']}"
        self.stdout.write(f"  {created['code']} {deal['companyName']} -> {deal['stage']}")
        if not reached(deal, 'sent'):
            return
        self.call(broker, 'post', f'{url}/interview/approve')
        token = self.call(broker, 'post', f'{url}/interview/invite')['sellerUrl'].rsplit('/', 1)[-1]
        seller = Client()
        questions = self.call(seller, 'get', f'/api/seller/{token}')['interview']['questions']
        if not reached(deal, 'in_progress'):
            return
        done = reached(deal, 'submitted')
        share = questions if done else questions[: len(questions) // 2]
        answers = [{'id': q['id'], 'answer': answer_for(q.get('prompt') or q.get('text') or '', deal), 'confirmed': done,
                    'notApplicable': False} for q in share]
        self.call(seller, 'patch', f'/api/seller/{token}/answers', {'answers': answers})
        if not done:
            return
        self.call(seller, 'post', f'/api/seller/{token}/submit')
        if not deal['years']:
            return
        upload = SimpleUploadedFile(f"{deal['companyName'].replace(' ', '_')}_PL_{deal['years'][0][0]}-{deal['years'][-1][0]}.csv",
                                    statement_csv(deal), content_type='text/csv')
        response = broker.post(f'{url}/files', {'file': upload, 'category': 'financial'})
        if response.status_code != 201:
            raise CommandError(f'statement upload failed: {response.content[:300]!r}')
        if not reached(deal, 'cim_ready'):
            return  # figures extracted from the statement, not yet verified: a realistic step-3 state
        rows = [{'year': y, 'revenue': r, 'grossProfit': round(r * m), 'sde': s, 'ebitda': round(s * 0.82),
                 'sourceNote': f'P&L {y} (CSV statement)', 'brokerVerified': True} for y, r, m, s in deal['years']]
        self.call(broker, 'patch', f'{url}/financials', {'financials': rows})
        self.call(broker, 'post', f'{url}/financials/approve', {})
        self.call(broker, 'post', f'{url}/cim/draft')
        if not reached(deal, 'listing_approved'):
            return
        self.approve_cim(broker, url)
        self.call(broker, 'patch', f'{url}/listings', deal['listing'])
        self.call(broker, 'post', f'{url}/listings/approve')
        day = timezone.localdate() + timedelta(days=4 if deal['stage'] == 'launched' else 9)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        self.call(broker, 'patch', f'{url}/launch', {'blastDate': day.isoformat(), 'blastPeriod': 'AM',
                                                     'channels': ['Website', 'BizBuySell', 'Email blast'],
                                                     'renewalInstructions': ''})
        if deal['stage'] != 'launched':
            return
        admin_email = next(e for (u, e) in users.values() if e.startswith('admin.') and
                           Membership.objects.filter(user=u, organization__name=deal['brand']).exists())
        admin = self.client_for(admin_email, password)
        self.call(admin, 'post', f'{url}/launch/events', {'kind': 'admin_ack'})
        self.call(admin, 'post', f'{url}/launch/events', {'kind': 'published',
                                                          'note': 'BizBuySell listing live; website listing published'})

    def approve_cim(self, broker, url):
        deal = self.call(broker, 'get', url)['deal']
        cim = deal['cim']
        if cim.get('status') != 'ready':
            raise CommandError(f"CIM not ready ({cim.get('status')}): {cim.get('render')}")
        for finding in cim.get('findings') or []:
            if finding.get('severity') in ('major', 'critical') and finding.get('status') == 'open':
                raise CommandError(f"CIM has an open {finding['severity']} finding: {finding.get('message')}")
        self.call(broker, 'post', f'{url}/cim/approve')

    def write_accounts(self, password):
        target = settings.PRIVATE_MEDIA_ROOT / 'demo_accounts.csv'
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(['role', 'brand', 'name', 'email', 'password'])
            for role, slug, email, full in PEOPLE:
                writer.writerow([role, slug or 'all brands', full, email, password])
        self.stdout.write(f'Accounts written to {target}')
