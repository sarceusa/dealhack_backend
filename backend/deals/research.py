"""Research & context (prototype G1.6.2 step7Research / researchSummary / addResearchFinding / researchReviewed).

Findings come from the automatic research when the deal is created (deals.auto_research: the company website and an
industry web search, each finding with its source page and the words it quotes) and from sources the broker enters (a
URL or an uploaded document, with a retrieval date). Every finding starts unverified until the broker checks it.
Nothing is shown as researched unless a source is on file. A review is bound to a fingerprint of the research
inputs, so a later change makes it stale.
"""
import hashlib
import json
import re
from datetime import date, timedelta

from django.utils import timezone

from .models import ResearchItem

TOPICS = [
    ('website', 'Company website'), ('products', 'Products & services'), ('model', 'Business model'),
    ('industry', 'Industry'), ('market', 'Market & competitive context'), ('customers', 'Customer segments'),
    ('growth', 'Growth opportunities'), ('rationale', 'Buyer investment rationale'),
]
TOPIC_KEYS = [k for k, _ in TOPICS]
URL_RE = re.compile(r'^(https?://)?[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?$', re.I)
# Interview rows used as internal evidence per topic (matched on section title or question text).
EVIDENCE_RE = {'products': re.compile(r'products|services|product &', re.I),
               'customers': re.compile(r'customers|clients|market', re.I),
               'growth': re.compile(r'growth', re.I)}


class ResearchError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def research_hash(deal):
    items = [[i.topic, i.statement, i.source_url or '', str(i.source_file_id or ''), i.retrieved_at.date().isoformat() if i.retrieved_at else '',
              bool(i.verified_at)] for i in deal.research_items.order_by('created_at')]
    raw = json.dumps([deal.website, deal.description, deal.industry, items], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def internal_evidence(deal):
    """Records already on file, per topic. Never presented as external research."""
    evidence = {k: [] for k in TOPIC_KEYS}
    if deal.website:
        evidence['website'].append({'text': deal.website, 'source': 'Broker intake', 'status': 'Provided, not independently verified'})
    if deal.description:
        evidence['model'].append({'text': deal.description, 'source': 'Broker intake', 'status': 'Broker-provided, not independently verified'})
    if deal.industry:
        evidence['industry'].append({'text': deal.industry, 'source': 'Broker classification at intake', 'status': 'Broker-provided'})
    interview = deal.interviews.order_by('-created_at').first()
    if interview:
        rows = [q for q in interview.questions.all() if (q.answer or '').strip()
                and q.answer_state in ('answered', 'confirmed', 'prefilled')]
        for topic, pattern in EVIDENCE_RE.items():
            for q in [q for q in rows if pattern.search(q.section_title) or pattern.search(q.prompt)][:3]:
                status = 'Broker prefill, awaiting seller confirmation' if q.answer_state == 'prefilled' else 'Seller-provided'
                evidence[topic].append({'text': q.answer[:300], 'source': f'Seller Interview: "{q.prompt[:70]}"', 'status': status})
    return evidence


def topic_status(findings, internal, connected=False):
    if any(f['verified'] for f in findings):
        return 'Verified by broker', 'good'
    if findings:
        return 'Sourced, awaiting verification', 'amber'
    if internal:
        return 'Internal evidence only, external research pending', 'info'
    if connected:
        return 'Pending: research found nothing on this; add findings by hand', 'muted'
    return 'Pending: no research service connected, manual research required', 'muted'


def serialize_item(item):
    """added_by None: a finding of the automatic research (deals.auto_research)."""
    return {'_id': str(item.id), 'topic': item.topic, 'finding': item.statement, 'quote': item.quote or '',
            'source': item.source_url or (item.source_file.original_name if item.source_file else ''),
            'sourceFileId': str(item.source_file_id) if item.source_file_id else None,
            'retrievedAt': item.retrieved_at.date().isoformat() if item.retrieved_at else '',
            'verified': bool(item.verified_at),
            'unread': item.added_by_id is None and item.confidence == 'low',  # the server could not open the page: the broker checks it there
            'status': 'Verified by broker' if item.verified_at else 'Unverified',
            'verifiedBy': (item.verified_by.full_name or item.verified_by.email) if item.verified_by else None,
            'by': (item.added_by.full_name or item.added_by.email) if item.added_by else 'AI research'}


def auto_status(deal):
    """What the automatic research did for this deal (Deal.auto_research), for the Research & context page."""
    from .auto_research import comparables_state, enabled

    record = deal.auto_research or {}
    return {'enabled': enabled(), 'website': record.get('website'), 'industry': record.get('industry'), 'comparables': comparables_state(deal)}


def summary(deal):
    items = [serialize_item(i) for i in deal.research_items.select_related('source_file', 'verified_by', 'added_by').order_by('created_at')]
    internal = internal_evidence(deal)
    auto = auto_status(deal)
    topics = []
    for key, label in TOPICS:
        findings = [i for i in items if i['topic'] == key]
        status, tone = topic_status(findings, internal[key], connected=auto['enabled'])
        topics.append({'key': key, 'label': label, 'findings': findings, 'internal': internal[key], 'status': status,
                       'tone': tone, 'pending': status.startswith('Pending')})
    current = research_hash(deal)
    reviewed = None
    if deal.research_reviewed_at:
        reviewed = {'at': deal.research_reviewed_at.isoformat(), 'current': deal.research_reviewed_hash == current,
                    'by': (deal.research_reviewed_by.full_name or deal.research_reviewed_by.email) if deal.research_reviewed_by else None}
    return {'topics': topics, 'reviewed': reviewed, 'verified': sum(1 for i in items if i['verified']), 'total': len(items),
            'pending': [t['label'] for t in topics if t['pending']], 'auto': auto}


def add_finding(deal, data, user):
    if not isinstance(data, dict):
        raise ResearchError('Expected a JSON object')
    topic = str(data.get('topic') or '')
    if topic not in TOPIC_KEYS:
        raise ResearchError('Choose a topic')
    finding = str(data.get('finding') or '').strip()
    if not finding:
        raise ResearchError('Enter the finding')
    source = str(data.get('source') or '').strip()
    file_id = str(data.get('sourceFileId') or '')
    stored = None
    if file_id:
        stored = next((f for f in deal.files.filter(deleted_at__isnull=True, storage_key__isnull=False) if str(f.id) == file_id), None)
        if stored is None:
            raise ResearchError('That document is not uploaded to this deal')
    elif not URL_RE.match(source):
        raise ResearchError('Enter a source URL or choose an uploaded document')
    try:
        retrieved = date.fromisoformat(str(data.get('retrievedAt') or ''))
    except ValueError:
        raise ResearchError('Enter the retrieval date')
    if retrieved > timezone.localdate() + timedelta(days=1):
        raise ResearchError('The retrieval date cannot be in the future')
    verified = data.get('status') == 'Verified by broker'
    now = timezone.now()
    return ResearchItem.objects.create(
        deal=deal, topic=topic, statement=finding[:4000], source_url=None if stored else source[:1000], source_file=stored,
        retrieved_at=timezone.make_aware(timezone.datetime.combine(retrieved, timezone.datetime.min.time())),
        added_by=user, verified_by=user if verified else None, verified_at=now if verified else None)


def _item(deal, item_id):
    item = next((i for i in deal.research_items.all() if str(i.id) == str(item_id)), None)
    if item is None:
        raise ResearchError('That finding is not part of this deal', status=404)
    return item


def set_verified(deal, item_id, verified, user):
    item = _item(deal, item_id)
    item.verified_by, item.verified_at = (user, timezone.now()) if verified else (None, None)
    item.save()
    return item


def delete_finding(deal, item_id):
    _item(deal, item_id).delete()


def mark_reviewed(deal, user):
    deal.research_reviewed_hash = research_hash(deal)
    deal.research_reviewed_by, deal.research_reviewed_at = user, timezone.now()
    deal.save(update_fields=['research_reviewed_hash', 'research_reviewed_by', 'research_reviewed_at', 'updated_at'])
    return deal


def validity_entry(deal):
    """Advisory: research never blocks a step (the prototype only gates it in its optional seven-stage mode)."""
    if not deal.research_reviewed_at:
        return 'pending', 'Research not reviewed yet'
    if deal.research_reviewed_hash != research_hash(deal):
        return 'stale', 'Research changed after it was reviewed: review it again'
    return 'current', f'Reviewed {deal.research_reviewed_at:%b %d, %Y}'


def verified_findings(deal, topics=None):
    qs = deal.research_items.filter(verified_at__isnull=False).select_related('source_file').order_by('topic', 'created_at')
    return [serialize_item(i) for i in qs if topics is None or i.topic in topics]
