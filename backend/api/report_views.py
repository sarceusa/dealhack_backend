"""COST-09: GET reports/monthly?month=YYYY-MM[&format=csv] (operations.reports). The owner sees every brand, an
administrator their brands; brokers get 403 (admin_orgs)."""
import csv

from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from operations import reports

from .console_views import admin_orgs
from .views import ApiError, api_view


@api_view('GET')
def monthly_report(request):
    orgs = list(admin_orgs(request))
    month = request.GET.get('month') or timezone.localtime().strftime('%Y-%m')
    try:
        reports.month_bounds(month)
    except ValueError:
        raise ApiError('month must be YYYY-MM')
    from deals.permissions import user_role

    data = reports.report(orgs, month, unscoped=user_role(request.user) == 'owner')
    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="DealHack_monthly_report_{data["month"]}.csv"'
        csv.writer(response).writerows(reports.csv_rows(data))
        return response
    return JsonResponse(data)


# ---- COST-04: model quality-cost benchmarks (owner console > Quality benchmarks) ----------------------------

BENCH_DAYS = 90


def _benchmark_rows():
    from datetime import timedelta

    from django.db.models import Count, Q, Sum

    from operations.models import AiCall, AiModel

    since = timezone.now() - timedelta(days=BENCH_DAYS)
    rows = []
    for model in AiModel.objects.order_by('provider', 'tier', 'name'):
        calls = AiCall.objects.filter(model=model, created_at__gte=since, is_development=False)
        agg = calls.aggregate(n=Count('id'), failed=Count('id', filter=Q(succeeded=False)), t=Sum('cost_usd'))
        n = agg['n'] or 0
        tasks = [{'task': t['task_type'], 'calls': t['c']} for t in calls.values('task_type').annotate(c=Count('id')).order_by('-c')[:6]]
        rows.append({'_id': str(model.id), 'provider': model.provider, 'name': model.name, 'tier': model.tier,
                     'active': model.is_active, 'score': (model.benchmarks or {}).get('*'),
                     'price': {'input': float(model.input_usd_per_mtok), 'output': float(model.output_usd_per_mtok)},
                     'calls': n, 'failureRate': round((agg['failed'] or 0) / n, 3) if n else None,
                     'costPerCall': round(float(agg['t'] or 0) / n, 4) if n else None, 'tasks': tasks,
                     'note': (model.benchmarks or {}).get('note', '')})
    return rows


@api_view('GET')
def owner_benchmarks(request):
    from .console_views import require_owner

    require_owner(request)
    return JsonResponse({'models': _benchmark_rows(), 'days': BENCH_DAYS})


@api_view('PATCH')
def owner_benchmark(request, model_id):
    from operations.models import AiModel, AuditEvent

    from .console_views import require_owner
    from .views import read_json

    require_owner(request)
    model = AiModel.objects.filter(id=model_id).first()
    if model is None:
        raise ApiError('Model not found', status=404)
    data = read_json(request)
    try:
        score = float(data.get('score'))
    except (TypeError, ValueError):
        raise ApiError('The score must be a number from 0 to 1')
    if not 0 <= score <= 1:
        raise ApiError('The score must be a number from 0 to 1')
    before = (model.benchmarks or {}).get('*')
    note = str(data.get('note') or '').strip()[:300]
    model.benchmarks = {**(model.benchmarks or {}), '*': round(score, 3), **({'note': note} if note else {})}
    model.save(update_fields=['benchmarks', 'updated_at'])
    AuditEvent.objects.create(actor=request.user, action='benchmark.updated', object_type='ai_model', object_id=str(model.id),
                              data={'model': f'{model.provider}/{model.name}', 'from': before, 'to': model.benchmarks['*'], 'note': note})
    return JsonResponse({'models': _benchmark_rows(), 'days': BENCH_DAYS, 'notice': f'Score saved for {model.name}.'})


# ---- TST-04: launch exit gate (owner console > Launch readiness) ---------------------------------------

@api_view('GET')
def owner_launch(request):
    from operations import launch_gate

    from .console_views import require_owner

    require_owner(request)
    return JsonResponse(launch_gate.status())


@api_view('POST')
def owner_launch_signoff(request):
    from operations import launch_gate

    from .console_views import require_owner
    from .views import read_json

    require_owner(request)
    data = read_json(request)
    try:
        launch_gate.sign(request.user, data.get('key'), data.get('note'), withdraw=bool(data.get('withdraw')))
    except ValueError as exc:
        raise ApiError(str(exc))
    return JsonResponse(launch_gate.status())


@api_view('POST')
def owner_launch_declare(request):
    from operations import launch_gate

    from .console_views import require_owner

    require_owner(request)
    try:
        launch_gate.declare(request.user)
    except PermissionError as exc:
        raise ApiError(str(exc), status=409)
    return JsonResponse({**launch_gate.status(), 'notice': 'DealHack is declared live.'})


# ---- OPS-03/04/06: QA runs, incidents, deployment (owner console > System health) -----------------------

def _qa_payload():
    from operations.models import ChangeProposal, Incident, QaRun

    runs = [{'_id': str(r.id), 'trigger': r.trigger, 'state': r.state, 'checks': r.checks, 'at': r.created_at.isoformat()}
            for r in QaRun.objects.order_by('-created_at')[:10]]
    incidents = [{'_id': str(i.id), 'kind': i.kind, 'title': i.title, 'occurrences': i.occurrences, 'status': i.status,
                  'note': i.note or '', 'lastSeen': i.last_seen.isoformat() if i.last_seen else None,
                  'proposal': str(i.proposal_id) if i.proposal_id else None}
                 for i in Incident.objects.order_by('-last_seen')[:20]]
    platform = [{'_id': str(p.id), 'title': p.title, 'status': p.status, 'commitSha': p.commit_sha or '',
                 'description': p.description, 'verification': (p.payload or {}).get('verification'),
                 'previousSha': (p.payload or {}).get('previousSha') or '', 'at': p.updated_at.isoformat()}
                for p in ChangeProposal.objects.filter(scope='platform').order_by('-updated_at')[:20]]
    from django.conf import settings
    return {'runs': runs, 'incidents': incidents, 'proposals': platform,
            'deployReady': bool(getattr(settings, 'GITHUB_DEPLOY_TOKEN', '') and getattr(settings, 'GITHUB_REPO', ''))}


@api_view('GET', 'POST')
def owner_qa(request):
    from operations import qa_agent

    from .console_views import require_owner

    require_owner(request)
    if request.method == 'POST':
        qa_agent.run_checks('manual')
        qa_agent.collect_incidents()
    return JsonResponse(_qa_payload())


def _proposal(proposal_id):
    from operations.models import ChangeProposal

    p = ChangeProposal.objects.filter(id=proposal_id).first()
    if p is None:
        raise ApiError('Change not found', status=404)
    return p


@api_view('POST')
def owner_proposal_deploy(request, proposal_id):
    from operations import qa_agent

    from .console_views import require_owner
    from .views import read_json

    require_owner(request)
    try:
        qa_agent.deploy(_proposal(proposal_id), read_json(request).get('commitSha'), request.user)
    except qa_agent.DeployRefused as exc:
        raise ApiError(str(exc), status=exc.status)
    return JsonResponse({**_qa_payload(), 'notice': 'Deployment started. A QA run checks it in about 10 minutes.'})


@api_view('POST')
def owner_proposal_rollback(request, proposal_id):
    from operations import qa_agent

    from .console_views import require_owner

    require_owner(request)
    try:
        qa_agent.rollback(_proposal(proposal_id), request.user)
    except qa_agent.DeployRefused as exc:
        raise ApiError(str(exc), status=exc.status)
    return JsonResponse({**_qa_payload(), 'notice': 'Rollback started: the previous commit is being deployed.'})
