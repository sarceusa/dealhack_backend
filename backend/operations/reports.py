"""COST-09 / COST-10: the monthly optimization report (D65).

For a calendar month and the brands the reader may see: AI spend and calls (production only), the premium escalation
rate, effective cost per accepted interview (submitted), OM (CIM approved) and listing copy (approved), relaunches,
Major or Critical findings per CIM version, median days from deal creation to CIM approval, and the change against the
previous month. Development-agent usage (AiCall.is_development) is reported apart, never mixed into production costs."""
import calendar
import statistics
from datetime import datetime
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from .models import AiCall


def month_bounds(text):
    """(start, end, 'YYYY-MM') for a 'YYYY-MM' string in the server's time zone; ValueError when invalid."""
    year, month = (int(x) for x in str(text or '').split('-'))
    if not (1 <= month <= 12 and 2000 <= year <= 2100):
        raise ValueError('month')
    start = timezone.make_aware(datetime(year, month, 1))
    end = timezone.make_aware(datetime(year + (month == 12), month % 12 + 1, 1))
    return start, end, f'{year:04d}-{month:02d}'


def previous_month(text):
    year, month = (int(x) for x in text.split('-'))
    return f'{year - (month == 1):04d}-{(month - 2) % 12 + 1:02d}'


def _money(value):
    return round(float(value or Decimal('0')), 2)


def _per(cost, count):
    return round(cost / count, 2) if count else None


def figures(orgs, text, unscoped=False):
    from collateral.models import CimVersion, Launch, ListingVersion, ReviewItem
    from interviews.models import Interview

    start, end, _ = month_bounds(text)
    in_month = {'created_at__gte': start, 'created_at__lt': end}
    calls = AiCall.objects.filter(**in_month).filter(Q(organization__in=orgs) | Q(deal__organization__in=orgs)).distinct()
    production, development = calls.filter(is_development=False), calls.filter(is_development=True)
    if unscoped:  # the owner: development agents work for no brand (review I10)
        development = AiCall.objects.filter(**in_month, is_development=True).filter(
            Q(organization__in=orgs) | Q(deal__organization__in=orgs) | Q(organization__isnull=True, deal__isnull=True)).distinct()
    spend = lambda qs: _money(AiCall.objects.filter(id__in=qs.values('id')).aggregate(t=Sum('cost_usd'))['t'])  # noqa: E731
    count = production.count()
    premium = production.filter(model__tier='premium').count()
    deal_scope = {'deal__organization__in': orgs}
    interviews = Interview.objects.filter(submitted_at__gte=start, submitted_at__lt=end, **deal_scope).count()
    approved = list(CimVersion.objects.filter(approved_at__gte=start, approved_at__lt=end, **deal_scope).select_related('deal'))
    listings = ListingVersion.objects.filter(approved_at__gte=start, approved_at__lt=end, **deal_scope).count()
    relaunches = Launch.objects.filter(number__gte=1, **in_month, **deal_scope).count()
    versions = CimVersion.objects.filter(**in_month, **deal_scope)
    majors = ReviewItem.objects.filter(cim__in=versions, kind='finding', severity__in=['major', 'critical']).count()
    days = [(c.approved_at - c.deal.created_at).total_seconds() / 86400 for c in approved]
    interview_spend = spend(production.filter(task_type__startswith='interview'))
    cim_spend = spend(production.filter(task_type__startswith='cim'))
    listing_spend = spend(production.filter(task_type__startswith='listing'))
    version_count = versions.count()
    return {
        'spendUsd': spend(production), 'calls': count, 'failedCalls': production.filter(succeeded=False).count(),
        'premiumRate': round(premium / count, 3) if count else None,
        'interviewsAccepted': interviews, 'costPerInterview': _per(interview_spend, interviews),
        'omsAccepted': len(approved), 'costPerOm': _per(cim_spend, len(approved)),
        'listingsAccepted': listings, 'costPerListing': _per(listing_spend, listings), 'relaunches': relaunches,
        'cimVersions': version_count, 'majorFindings': majors,
        'majorFindingsPerVersion': round(majors / version_count, 2) if version_count else None,
        'medianDaysToAcceptance': round(statistics.median(days), 1) if days else None,
        '_development': {'calls': development.count(), 'spendUsd': spend(development)},
        '_byTask': [{'task': r['task_type'], 'calls': r['n'], 'spendUsd': _money(r['t'])}
                    for r in production.values('task_type').annotate(n=Count('id'), t=Sum('cost_usd')).order_by('-t')],
    }


CHANGED = ('spendUsd', 'calls', 'premiumRate', 'costPerInterview', 'costPerOm', 'costPerListing', 'majorFindingsPerVersion',
           'medianDaysToAcceptance')


def report(orgs, text, unscoped=False):
    current = figures(orgs, text, unscoped)
    previous = figures(orgs, previous_month(text), unscoped)
    change = {k: (round(current[k] - previous[k], 3) if current[k] is not None and previous[k] is not None else None)
              for k in CHANGED}
    return {'month': month_bounds(text)[2], 'previousMonth': previous_month(text), 'brands': [o.name for o in orgs],
            'development': current.pop('_development'), 'byTask': current.pop('_byTask'),
            'current': current, 'previous': {k: v for k, v in previous.items() if not k.startswith('_')}, 'change': change,
            'monthName': calendar.month_name[int(text.split('-')[1])]}


CSV_ROWS = [  # (label, key, kind)
    ('AI spend (USD)', 'spendUsd', 'money'), ('AI calls', 'calls', 'int'), ('Failed AI calls', 'failedCalls', 'int'),
    ('Premium escalation rate', 'premiumRate', 'pct'), ('Interviews accepted', 'interviewsAccepted', 'int'),
    ('Cost per accepted interview (USD)', 'costPerInterview', 'money'), ('OMs accepted', 'omsAccepted', 'int'),
    ('Cost per accepted OM (USD)', 'costPerOm', 'money'), ('Listing copy accepted', 'listingsAccepted', 'int'),
    ('Cost per accepted listing (USD)', 'costPerListing', 'money'), ('Relaunches', 'relaunches', 'int'),
    ('CIM versions', 'cimVersions', 'int'), ('Major findings per CIM version', 'majorFindingsPerVersion', 'num'),
    ('Median days to OM acceptance', 'medianDaysToAcceptance', 'num'),
]


def _cell(value, kind):
    if value is None:
        return ''
    return {'money': f'{value:.2f}', 'pct': f'{value * 100:.1f}%', 'int': str(value)}.get(kind, f'{value}')


def csv_rows(data):
    rows = [['Measure', data['month'], data['previousMonth'], 'Change']]
    for label, key, kind in CSV_ROWS:
        rows.append([label, _cell(data['current'][key], kind), _cell(data['previous'][key], kind),
                     _cell(data['change'].get(key), kind) if key in data['change'] else ''])
    rows.append(['Development agents: calls', str(data['development']['calls']), '', ''])
    rows.append(['Development agents: spend (USD)', f"{data['development']['spendUsd']:.2f}", '', ''])
    rows.append(['', '', '', ''])
    rows.append(['AI spend by task', 'Calls', 'Spend (USD)', ''])
    rows += [[t['task'], str(t['calls']), f"{t['spendUsd']:.2f}", ''] for t in data['byTask']]
    return rows
