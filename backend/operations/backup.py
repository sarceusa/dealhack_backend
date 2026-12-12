"""Owner-only deal backup: export one deal as JSON, import it as a NEW deal copy (never overwrites).

The export carries the intake, the interview (questions and answers), the current financial rows and, for reference,
the CIM pages, listing copy and file list. Import recreates the intake, interview answers and financial rows as
drafts. Approvals, generated documents and uploaded files are not copied: the copy must be reviewed and approved
again, and files must be uploaded again.
"""
import re
import uuid

from django.db import IntegrityError, transaction
from django.utils import timezone

FORMAT = 'dealhack-deal-export'
VERSION = 1
INTAKE = ('company_name', 'website', 'owner_name', 'owner_email', 'owner_phone', 'industry', 'description',
          'broker_notes', 'price_type', 'asking_price', 'reported_earnings', 'sba_status', 'code_name', 'descriptor',
          'anonymity_terms')
QUESTION = ('section_title', 'section_position', 'position', 'prompt', 'answer', 'answer_state', 'is_required',
            'na_reason', 'allow_na', 'kind', 'columns', 'settings')  # pictures are files: not copied


class BackupError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool, list, dict)):
        return value
    return str(value)


def export_deal(deal):
    from collateral.listings import payload
    from deals.financials import current_review, review_rows

    interview = deal.interviews.order_by('-created_at').first()
    review = current_review(deal)
    return {
        'format': FORMAT, 'version': VERSION, 'exportedAt': timezone.now().isoformat(),
        'source': {'code': deal.code, 'brand': deal.organization.name, 'brandSlug': deal.organization.slug,
                   'broker': deal.broker.email, 'stage': deal.stage},
        'deal': {k: _plain(getattr(deal, k)) for k in INTAKE},
        'interview': {'status': interview.status, 'version': interview.version,
                      'questions': [{k: _plain(getattr(q, k)) for k in QUESTION}
                                    for q in interview.questions.order_by('section_position', 'position')]} if interview else None,
        'financials': {'rows': [{k: v for k, v in r.items() if k not in ('sourceFileId', 'sourceFileName')}
                                for r in review_rows(review)],
                       'newerBusiness': bool(getattr(review, 'newer_business', False)),
                       'newerBusinessNote': getattr(review, 'newer_business_note', '') or ''} if review else None,
        'cim': [{'number': c.number, 'status': c.status, 'pages': c.pages} for c in deal.cim_versions.order_by('number')],
        'listings': [{'number': v.number, 'status': v.status, **payload(v)} for v in deal.listing_versions.order_by('number')],
        'files': [{'name': f.original_name, 'category': f.category, 'size': f.size_bytes, 'sha256': f.sha256}
                  for f in deal.files.filter(deleted_at__isnull=True, storage_key__isnull=False)],
    }


def _validate(data):
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise BackupError('This is not a DealHack deal export')
    if data.get('version') != VERSION:
        raise BackupError(f'Unsupported export version {data.get("version")}; this server reads version {VERSION}')
    if not isinstance(data.get('deal'), dict):
        raise BackupError('The export has no deal section')
    return data


@transaction.atomic
def import_deal(data, organization, broker, user):
    """Create a new deal from an export. Returns (deal, notes)."""
    from accounts.models import Membership
    from api.views import deal_code
    from deals.financials import FinancialError, save_rows
    from deals.models import Deal
    from interviews.models import Interview, Question
    from interviews.services import snapshot

    data = _validate(data)
    if not Membership.objects.filter(user=broker, organization=organization, is_active=True).exists():
        raise BackupError(f'{broker.email} is not an active member of {organization.name}')
    source = data.get('source') or {}
    fields = {k: data['deal'].get(k) for k in INTAKE if k in data['deal']}
    note = f"Imported copy of {source.get('code', 'an exported deal')} ({timezone.now():%Y-%m-%d})."
    fields['broker_notes'] = '\n'.join(x for x in (fields.get('broker_notes') or '', note) if x)
    fields['code_name'] = (fields.get('code_name') or '')[:70] or None
    deal = Deal(organization=organization, broker=broker, **fields)
    for attempt in range(5):
        try:
            with transaction.atomic():
                deal.code = deal_code(organization)
                deal.full_clean()
                deal.save()
            break
        except IntegrityError:
            deal.id = uuid.uuid4()
            if attempt == 4:
                raise BackupError('Could not allocate a deal code; try again', status=409)
    notes = [note]

    interview_data = data.get('interview') or None
    interview = Interview.objects.create(deal=deal, status=Interview.Status.EDITED)
    questions = (interview_data or {}).get('questions') or []
    for q in questions:
        if not isinstance(q, dict) or not str(q.get('prompt') or '').strip():
            continue
        values = {k: q[k] for k in QUESTION if k in q and q[k] is not None}
        Question.objects.create(interview=interview, **values)
    snapshot(interview, note=f"Imported from {source.get('code', 'an export')}")
    notes.append(f'{interview.questions.count()} interview questions copied as an edited draft (not sent).')

    financials = data.get('financials') or None
    if financials and financials.get('rows'):
        try:
            save_rows(deal, financials['rows'], user, extra={'newerBusiness': financials.get('newerBusiness', False),
                                                             'newerBusinessNote': financials.get('newerBusinessNote', '')})
            notes.append(f"{len(financials['rows'])} financial year(s) copied as a draft; approve them again.")
        except FinancialError as exc:
            notes.append(f'Financial rows were not copied: {exc}')
    skipped = [f"{len(data.get('cim') or [])} CIM version(s)", f"{len(data.get('listings') or [])} listing version(s)",
               f"{len(data.get('files') or [])} file(s)"]
    notes.append('Not copied (rebuild or upload again): ' + ', '.join(skipped) + '.')
    return deal, notes


SAFE_NAME = re.compile(r'[^A-Za-z0-9_-]+')


def export_filename(deal):
    return f"{SAFE_NAME.sub('_', deal.code)}_export_{timezone.now():%Y%m%d}.json"
