"""Owner console, phase 4: global overview, system health, SOW requirements ledger, client workflow rules,
and the owner-only deal backup (export JSON / import as a new copy)."""
import csv
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from accounts.models import Organization, User
from deals.models import Deal
from operations import backup
from operations.models import AiCall, ChangeProposal, EmailMessage, Job, OwnerDecision

from .console_views import log, require_owner
from .views import ApiError, api_view, read_json

DOCS = Path(settings.BASE_DIR).parent / 'docs'
LEDGER = DOCS / 'REQUIREMENTS_LEDGER.csv'
DECISIONS = DOCS / 'DECISION_LOG.md'
IMPORT_LIMIT = 5 * 1024 * 1024


# ---- global overview ----------------------------------------------------------------------

@api_view('GET')
def owner_overview(request):
    require_owner(request)
    since = timezone.now() - timedelta(days=30)
    month = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    stages = list(Deal.Stage.values)
    counts = {(r['organization__name'], r['stage']): r['n']
              for r in Deal.objects.values('organization__name', 'stage').annotate(n=Count('id'))}
    brands = []
    for org in Organization.objects.filter(is_active=True).order_by('name'):
        row = {s: counts.get((org.name, s), 0) for s in stages}
        spend = AiCall.objects.filter(Q(organization=org) | Q(deal__organization=org), created_at__gte=month).aggregate(
            t=Sum('cost_usd'))['t']
        brands.append({'brand': org.name, 'stages': row, 'total': sum(row.values()), 'aiSpendMonth': float(spend or 0)})
    return JsonResponse({
        'stages': stages, 'brands': brands, 'total': Deal.objects.count(),
        'createdLast30': Deal.objects.filter(created_at__gte=since).count(),
        'pendingApprovals': ChangeProposal.objects.filter(status=ChangeProposal.Status.PROPOSED).count(),
        'openDecisions': OwnerDecision.objects.filter(decided_at__isnull=True).count(),
        'failedJobs': Job.objects.filter(status__in=[Job.Status.FAILED, Job.Status.BLOCKED]).count(),
        'failedEmails': EmailMessage.objects.filter(status=EmailMessage.Status.FAILED).count(),
        'users': User.objects.filter(is_active=True).count(),
    })


# ---- system health ------------------------------------------------------------------------

def _age(dt):
    return int((timezone.now() - dt).total_seconds()) if dt else None


@api_view('GET')
def owner_health(request):
    require_owner(request)
    checks = []
    started = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT version()')
            version = cursor.fetchone()[0].split(',')[0]
        checks.append({'name': 'Database', 'state': 'ok',
                       'detail': f'{version} · {round((time.perf_counter() - started) * 1000, 1)} ms'})
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        checks.append({'name': 'Database', 'state': 'error', 'detail': f'{type(exc).__name__}: {exc}'})

    queued = Job.objects.filter(status__in=[Job.Status.QUEUED, Job.Status.RUNNING])
    oldest = queued.order_by('created_at').values_list('created_at', flat=True).first()
    age = _age(oldest)
    checks.append({'name': 'Job queue', 'state': 'warn' if age and age > 900 else 'ok',
                   'detail': f'{queued.count()} queued or running' + (f'; oldest {age // 60} min' if age else '')})
    failed = Job.objects.filter(status__in=[Job.Status.FAILED, Job.Status.BLOCKED])
    checks.append({'name': 'Failed or blocked jobs', 'state': 'warn' if failed.exists() else 'ok',
                   'detail': f'{failed.count()} need attention (Admin → Work queue)'})
    backlog = EmailMessage.objects.filter(status=EmailMessage.Status.QUEUED)
    email_age = _age(backlog.order_by('created_at').values_list('created_at', flat=True).first())
    failed_emails = EmailMessage.objects.filter(status=EmailMessage.Status.FAILED).count()
    checks.append({'name': 'Email outbox', 'state': 'warn' if failed_emails or (email_age and email_age > 900) else 'ok',
                   'detail': f'{backlog.count()} waiting, {failed_emails} failed'})

    status_file = getattr(settings, 'BACKUP_STATUS_FILE', '') or os.environ.get('BACKUP_STATUS_FILE', '')
    if not status_file:
        checks.append({'name': 'Last backup', 'state': 'warn',
                       'detail': 'Not configured: set BACKUP_STATUS_FILE to the file deploy/backup.sh writes'})
    elif not os.path.exists(status_file):
        checks.append({'name': 'Last backup', 'state': 'error', 'detail': f'No backup recorded yet ({status_file})'})
    else:
        at = datetime.fromtimestamp(os.path.getmtime(status_file), tz=dt_timezone.utc)
        hours = (timezone.now() - at).total_seconds() / 3600
        checks.append({'name': 'Last backup', 'state': 'ok' if hours <= 26 else 'error',
                       'detail': f'{at:%Y-%m-%d %H:%M} UTC ({hours:.0f} h ago)'})

    media = Path(settings.PRIVATE_MEDIA_ROOT)
    checks.append({'name': 'Private file storage', 'state': 'ok' if media.exists() and os.access(media, os.W_OK) else 'error',
                   'detail': 'Writable' if media.exists() and os.access(media, os.W_OK) else f'Not writable: {media}'})
    worst = 'error' if any(c['state'] == 'error' for c in checks) else 'warn' if any(c['state'] == 'warn' for c in checks) else 'ok'
    return JsonResponse({'state': worst, 'checks': checks, 'checkedAt': timezone.now().isoformat()})


# ---- SOW requirements ledger and client workflow rules -------------------------------------------

def ledger_rows():
    if not LEDGER.exists():
        raise ApiError('docs/REQUIREMENTS_LEDGER.csv is missing on this server', status=404)
    with LEDGER.open(encoding='utf-8', newline='') as handle:
        return list(csv.DictReader(handle))


@api_view('GET')
def owner_requirements(request):
    require_owner(request)
    rows = ledger_rows()
    if request.GET.get('format') == 'csv':
        response = HttpResponse(LEDGER.read_bytes(), content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="REQUIREMENTS_LEDGER.csv"'
        return response
    states = {}
    for r in rows:
        states[r.get('state') or 'Unknown'] = states.get(r.get('state') or 'Unknown', 0) + 1
    return JsonResponse({'requirements': rows, 'states': states})


TABLE_ROW = re.compile(r'^\|\s*([DQ]\d+)\s*\|\s*(.+?)\s*\|\s*(.*?)\s*\|\s*$')


@api_view('GET')
def owner_rules(request):
    """The decided rules (D#) and open client questions (Q#) from docs/DECISION_LOG.md."""
    require_owner(request)
    if not DECISIONS.exists():
        raise ApiError('docs/DECISION_LOG.md is missing on this server', status=404)
    decided, open_items = [], []
    for line in DECISIONS.read_text(encoding='utf-8').splitlines():
        match = TABLE_ROW.match(line)
        if not match:
            continue
        code, text, extra = match.groups()
        clean = lambda s: re.sub(r'\*\*|`', '', s)  # noqa: E731
        (decided if code.startswith('D') else open_items).append(
            {'code': code, 'text': clean(text), ('where' if code.startswith('D') else 'impact'): clean(extra)})
    return JsonResponse({'decided': decided, 'open': open_items})


# ---- backup: export / import as a new copy -------------------------------------------------------

@api_view('GET')
def owner_export(request, deal_id):
    require_owner(request)
    deal = Deal.objects.select_related('organization', 'broker').filter(id=deal_id).first()
    if deal is None:
        raise ApiError('Deal not found', status=404)
    data = backup.export_deal(deal)
    log(request, 'deal.exported', deal.organization, 'deal', deal.id, {'code': deal.code})
    response = HttpResponse(json.dumps(data, indent=2, default=str), content_type='application/json; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{backup.export_filename(deal)}"'
    return response


@api_view('POST')
def owner_import(request):
    require_owner(request)
    upload = request.FILES.get('file')
    if upload is not None:
        if upload.size > IMPORT_LIMIT:
            raise ApiError('The export file is larger than 5 MB')
        try:
            data = json.load(io.TextIOWrapper(upload.file, encoding='utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise ApiError('The file is not valid JSON')
        options = request.POST
    else:
        body = read_json(request)
        data, options = body.get('data'), body
    source = (data or {}).get('source') or {} if isinstance(data, dict) else {}
    org = (Organization.objects.filter(id=options.get('brandId'), is_active=True).first() if options.get('brandId') else
           Organization.objects.filter(slug=source.get('brandSlug'), is_active=True).first())
    if org is None:
        raise ApiError('Choose the brand for the imported copy')
    broker = (User.objects.filter(id=options.get('brokerId'), is_active=True).first() if options.get('brokerId') else
              User.objects.filter(email__iexact=source.get('broker') or '', is_active=True).first())
    if broker is None:
        raise ApiError('Choose the broker for the imported copy')
    try:
        deal, notes = backup.import_deal(data, org, broker, request.user)
    except backup.BackupError as exc:
        raise ApiError(str(exc), status=exc.status)
    log(request, 'deal.imported', org, 'deal', deal.id, {'code': deal.code, 'from': source.get('code', '')})
    return JsonResponse({'dealId': str(deal.id), 'code': deal.code, 'notes': notes,
                         'notice': f'Imported as a new deal {deal.code}. ' + ' '.join(notes[1:])}, status=201)


@api_view('GET')
def owner_deal_options(request):
    """Deals to export and brokers per brand to receive an import."""
    require_owner(request)
    from accounts.models import Membership

    members = Membership.objects.filter(is_active=True, user__is_active=True).select_related('user', 'organization')
    brokers = {}
    for m in members:
        brokers.setdefault(str(m.organization_id), []).append({'_id': str(m.user_id), 'name': m.user.full_name or m.user.email,
                                                               'role': m.role})
    return JsonResponse({
        'deals': [{'_id': str(d.id), 'code': d.code, 'company': d.company_name, 'brand': d.organization.name}
                  for d in Deal.objects.select_related('organization').order_by('-updated_at')[:500]],
        'brands': [{'_id': str(o.id), 'name': o.name, 'brokers': brokers.get(str(o.id), [])}
                   for o in Organization.objects.filter(is_active=True).order_by('name')],
    })
