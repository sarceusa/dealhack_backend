"""OPS-03 / OPS-04 / OPS-06 / OPS-07: supervisor/QA checks, the software developer agent and approval deployment (D68).

- Supervisor/QA (OPS-04): once a day (and after every deployment, or when the owner asks) the System health checks run
  with smoke checks (LibreOffice renders a one-slide deck, the AI providers are configured, email delivery, Fathom
  connections); each run is kept as a QaRun.
- Developer agent (OPS-03): failed or blocked jobs with the same kind and error signature become one Incident. The agent
  (on-demand code plus one AI call marked is_development, never a running model) reads the error and the source lines the
  traceback names, and writes the likely cause, how to reproduce it, a candidate patch and a test as a ChangeProposal
  (scope platform) for the owner, who is emailed. It never edits code or deploys by itself.
- Approval deployment (OPS-06): an approved proposal whose fix was reviewed and merged (its commit SHA) is deployed by
  the GitHub Actions "deploy" workflow; a QA run verifies it afterwards; "Roll back" redeploys the previous commit.
- No loops (OPS-07): an incident is diagnosed at most once a day, development AI spend has a daily cap
  (DEV_AGENT_DAILY_USD), the same failure is grouped rather than re-diagnosed, and at most MAX_DIAGNOSES run per pass."""
import hashlib
import json
import re
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import AiCall, AuditEvent, ChangeProposal, Incident, Job, QaRun

DAILY_EVERY = timedelta(hours=20)
WINDOW = timedelta(hours=24)
DIAGNOSE_EVERY = timedelta(hours=24)
MAX_DIAGNOSES = 2
VERIFY_AFTER = timedelta(minutes=10)
SHA_RE = re.compile(r'^[0-9a-f]{40}$')  # a full commit SHA: what actions/checkout needs
RANK = {'ok': 0, 'warn': 1, 'error': 2}

SYSTEM = (
    'You are the software maintenance agent of a Django + React application. From the failure and the source lines, '
    'write a short diagnosis for the engineer who will fix it. You cannot change code: propose. Reply with JSON only: '
    '{"cause": str, "reproduce": str, "patch": str (a unified diff or precise change), "test": str (a failing test to '
    'add first), "risk": str}. Say plainly when the source shown is not enough.')


class DeployRefused(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


# ---- OPS-04: checks -----------------------------------------------------------------------------

def smoke_checks():
    """Checks beyond System health: a real render, provider configuration, email delivery, Fathom connections."""
    from deals.models import FathomConnection

    from .launch_gate import _ai, _email

    checks = []
    try:
        from collateral.render import soffice_path, to_pdf
        from pptx import Presentation

        if not soffice_path():
            checks.append({'name': 'Render smoke test', 'state': 'error', 'detail': 'LibreOffice is not installed'})
        else:
            import io

            deck = Presentation()
            deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = 'DealHack QA'
            buffer = io.BytesIO()
            deck.save(buffer)
            pdf = to_pdf(buffer.getvalue(), '.pptx')
            checks.append({'name': 'Render smoke test', 'state': 'ok' if pdf[:4] == b'%PDF' else 'error',
                           'detail': f'One-slide deck rendered to PDF ({len(pdf) // 1024} KB)'})
    except Exception as exc:  # noqa: BLE001 - reported as a failed check
        checks.append({'name': 'Render smoke test', 'state': 'error', 'detail': f'{type(exc).__name__}: {exc}'[:300]})
    for check in (_ai(), _email()):
        checks.append({'name': check['label'], 'state': {'ok': 'ok', 'warn': 'warn'}.get(check['state'], 'warn'),
                       'detail': check['detail']})
    broken = FathomConnection.objects.exclude(last_error__isnull=True).exclude(last_error='').count()
    checks.append({'name': 'Fathom connections', 'state': 'warn' if broken else 'ok',
                   'detail': f'{broken} connection(s) report an error' if broken else 'No errors'})
    return checks


def run_checks(trigger):
    from .health import health_checks

    _, checks = health_checks()
    checks = checks + smoke_checks()
    state = max((c['state'] for c in checks), key=lambda s: RANK.get(s, 1), default='ok')
    return QaRun.objects.create(trigger=trigger, state=state, checks=checks)


def run_daily(now=None):
    now = now or timezone.now()
    if QaRun.objects.filter(trigger='daily', created_at__gte=now - DAILY_EVERY).exists():
        return None
    return run_checks('daily')


# ---- OPS-03: incidents and the developer agent ------------------------------------------------

def signature(kind, error):
    first = (error or '').strip().splitlines()[0] if (error or '').strip() else 'no error text'
    generic = re.sub(r"'[^']*'|\"[^\"]*\"|\b[0-9a-f]{8}-[0-9a-f-]{27,}\b|\d+", '#', first.lower())
    return hashlib.sha1(f'{kind}|{generic}'.encode()).hexdigest(), first[:200]


def collect_incidents(now=None):
    """Group the last 24 hours' failed or blocked jobs into incidents; a job is counted once."""
    now = now or timezone.now()
    jobs = Job.objects.filter(status__in=[Job.Status.FAILED, Job.Status.BLOCKED], updated_at__gte=now - WINDOW).order_by('updated_at')
    touched = 0
    for job in jobs:
        if (job.checkpoint or {}).get('incident'):  # counted on an earlier pass (review I9)
            continue
        sig, title = signature(job.kind, job.error)
        with transaction.atomic():
            incident, _ = Incident.objects.select_for_update().get_or_create(signature=sig, defaults={
                'kind': job.kind, 'title': title, 'sample_error': (job.error or '')[:4000]})
            if str(job.id) in incident.job_ids:
                continue
            incident.job_ids = (incident.job_ids + [str(job.id)])[-50:]
            incident.occurrences += 1
            incident.last_seen = now
            if incident.status == 'resolved':  # it came back
                incident.status = 'open'
            incident.save()
            Job.objects.filter(id=job.id).update(checkpoint={**(job.checkpoint or {}), 'incident': sig})
            touched += 1
    return touched


def source_excerpts(text, around=12, limit=3):
    """The project source lines a traceback names (never files outside the project or in installed packages)."""
    root = Path(settings.BASE_DIR).resolve()
    out = []
    for path, line in re.findall(r'File "([^"]+)", line (\d+)', text or ''):
        try:
            file = Path(path).resolve()
        except OSError:
            continue
        if file.suffix != '.py' or 'site-packages' in file.parts or root not in file.parents or not file.exists():
            continue
        lines = file.read_text(encoding='utf-8', errors='replace').splitlines()
        n = int(line)
        start = max(0, n - around - 1)
        out.append({'file': str(file.relative_to(root)), 'line': n,
                    'code': '\n'.join(f'{i + 1}: {lines[i]}' for i in range(start, min(len(lines), n + around)))})
        if len(out) >= limit:
            break
    return out


def development_spend_today(now=None):
    now = now or timezone.now()
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return AiCall.objects.filter(is_development=True, created_at__gte=start).aggregate(t=Sum('cost_usd'))['t'] or Decimal('0')


def _validate(text):
    from .ai import extract_json

    try:
        data = extract_json(text)
    except ValueError:
        return 'Reply with the JSON object only.'
    return None if isinstance(data, dict) and str(data.get('cause') or '').strip() else 'The JSON needs a "cause".'


def diagnose(incident, now=None):
    """The developer agent's proposal for the incident, or None when a loop guard stops it."""
    from .ai import ai_complete, extract_json

    now = now or timezone.now()
    if incident.status == 'resolved' or (incident.diagnosed_at and incident.diagnosed_at > now - DIAGNOSE_EVERY):
        return None
    cap = Decimal(str(getattr(settings, 'DEV_AGENT_DAILY_USD', 2)))
    if development_spend_today(now) >= cap:
        Incident.objects.filter(id=incident.id).update(note=f'Waiting: the daily development AI budget (${cap}) is used up.')
        return None
    request = {'jobKind': incident.kind, 'occurrences': incident.occurrences, 'error': incident.sample_error[:3000],
               'source': source_excerpts(incident.sample_error)}
    text = ai_complete('dev_diagnosis', 'Diagnose this failure.\n' + json.dumps(request, ensure_ascii=False), system=SYSTEM,
                       agent='developer', is_development=True, validate=_validate, use_cache=False)
    data = extract_json(text)
    part = lambda key: str(data.get(key) or '').strip() or 'Not given.'  # noqa: E731
    description = (f"Recurring failure in **{incident.kind}** ({incident.occurrences} time(s)): {incident.title}\n\n"
                   f"**Likely cause**\n{part('cause')}\n\n**How to reproduce**\n{part('reproduce')}\n\n"
                   f"**Candidate patch** (proposed by the developer agent; review it in a pull request)\n{part('patch')}\n\n"
                   f"**Test to add first**\n{part('test')}\n\n**Risk**\n{part('risk')}")
    with transaction.atomic():
        proposal = ChangeProposal.objects.create(title=f'Fix: {incident.title}'[:200], description=description,
                                                 scope=ChangeProposal.Scope.PLATFORM, occurrences=incident.occurrences,
                                                 payload={'incident': str(incident.id), 'diagnosis': data, 'agent': 'developer'})
        incident.status, incident.proposal, incident.diagnosed_at, incident.note = 'proposed', proposal, now, None
        incident.save(update_fields=['status', 'proposal', 'diagnosed_at', 'note', 'updated_at'])
        AuditEvent.objects.create(actor=None, action='dev_agent.proposed', object_type='change_proposal',
                                  object_id=str(proposal.id), data={'incident': str(incident.id), 'kind': incident.kind})
    _email_owners(proposal, incident)
    return proposal


def _email_owners(proposal, incident):
    from accounts.models import User

    from .email import queue_email

    owners = list(User.objects.filter(is_owner=True, is_active=True).values_list('email', flat=True))
    if owners:
        link = f"{settings.FRONTEND_ORIGIN.rstrip('/')}/owner/approvals" if getattr(settings, 'FRONTEND_ORIGIN', '') else ''
        queue_email(kind='dev_proposal', deal=None, to=owners, subject=f'DealHack fix proposed: {incident.title[:80]}',
                    template='dev_proposal', dedupe_key=f'dev-proposal-{proposal.id}',
                    context={'title': incident.title, 'kind': incident.kind, 'occurrences': incident.occurrences,
                             'cause': (proposal.payload.get('diagnosis') or {}).get('cause', ''), 'link': link})


# ---- OPS-06: approval deployment ----------------------------------------------------------------

def _dispatch_ready():
    if not getattr(settings, 'GITHUB_DEPLOY_TOKEN', '') or not getattr(settings, 'GITHUB_REPO', ''):
        raise DeployRefused('Deployment is not set up: add GITHUB_DEPLOY_TOKEN and GITHUB_REPO to the server variables '
                            '(and RAILWAY_TOKEN to the repository secrets for the deploy workflow).')


def _dispatch(sha):
    _dispatch_ready()
    token, repo = settings.GITHUB_DEPLOY_TOKEN, settings.GITHUB_REPO
    workflow = getattr(settings, 'GITHUB_DEPLOY_WORKFLOW', 'deploy.yml')
    body = json.dumps({'ref': getattr(settings, 'GITHUB_DEPLOY_REF', 'main'), 'inputs': {'sha': sha}}).encode()
    request = urllib.request.Request(f'https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches', data=body,
                                     method='POST', headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                                                             'User-Agent': 'DealHack/1.0', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=20):
            pass
    except urllib.error.HTTPError as exc:
        raise DeployRefused(f'GitHub refused to start the deploy workflow ({exc.code}).', status=502)
    except (urllib.error.URLError, OSError):
        raise DeployRefused('GitHub could not be reached; try again.', status=502)


def _latest_deployed(exclude=None):
    """The most recently deployed change, by its deployment time (updated_at moves when it is verified)."""
    deployed = [p for p in ChangeProposal.objects.filter(status=ChangeProposal.Status.DEPLOYED).exclude(id=exclude)
                if (p.payload or {}).get('deployedAt')]
    return max(deployed, key=lambda p: p.payload['deployedAt'], default=None)


def _current_sha(exclude=None):
    """The commit production runs now: the release the server reports (RELEASE_SHA, set by Railway), else the latest
    change deployed from here."""
    running = getattr(settings, 'RELEASE_SHA', '') or ''
    if running:
        return running
    last = _latest_deployed(exclude)
    return last.commit_sha if last else ''


def deploy(proposal, sha, user):
    if proposal.status != ChangeProposal.Status.APPROVED:
        raise DeployRefused('Only an approved change can be deployed.')
    sha = str(sha or '').strip().lower()
    if not SHA_RE.match(sha):
        raise DeployRefused('Give the full 40-character commit SHA of the reviewed, merged fix.', status=400)
    _dispatch_ready()
    previous = _current_sha(exclude=proposal.id)
    payload = {**(proposal.payload or {}), 'previousSha': previous, 'deployedAt': timezone.now().isoformat(),
               'deployedBy': user.full_name or user.email, 'verifyAfter': (timezone.now() + VERIFY_AFTER).isoformat()}
    # Claim the change first: a second click finds it no longer approved and dispatches nothing (review I1).
    claimed = ChangeProposal.objects.filter(id=proposal.id, status=ChangeProposal.Status.APPROVED).update(
        status=ChangeProposal.Status.DEPLOYED, commit_sha=sha, payload=payload, updated_at=timezone.now())
    if not claimed:
        raise DeployRefused('This change is already being deployed.')
    try:
        _dispatch(sha)
    except DeployRefused:
        ChangeProposal.objects.filter(id=proposal.id).update(status=ChangeProposal.Status.APPROVED, commit_sha=None,
                                                             payload=proposal.payload or {}, updated_at=timezone.now())
        raise
    proposal.refresh_from_db()
    AuditEvent.objects.create(actor=user, action='change.deployed', object_type='change_proposal', object_id=str(proposal.id),
                              data={'sha': sha, 'previous': previous})
    return proposal


def rollback(proposal, user):
    if proposal.status != ChangeProposal.Status.DEPLOYED:
        raise DeployRefused('Only a deployed change can be rolled back.')
    latest = _latest_deployed()
    if latest is not None and latest.id != proposal.id:
        raise DeployRefused(f'A later change is live ("{latest.title}"); roll that back first.')
    previous = (proposal.payload or {}).get('previousSha')
    if not previous:
        raise DeployRefused('The commit deployed before this change is not known; redeploy it from Railway.')
    _dispatch(previous)
    proposal.status = ChangeProposal.Status.ROLLED_BACK
    proposal.payload = {**(proposal.payload or {}), 'rolledBackAt': timezone.now().isoformat(),
                        'rolledBackBy': user.full_name or user.email, 'verifyAfter': (timezone.now() + VERIFY_AFTER).isoformat()}
    proposal.save(update_fields=['status', 'payload', 'updated_at'])
    AuditEvent.objects.create(actor=user, action='change.rolled_back', object_type='change_proposal', object_id=str(proposal.id),
                              data={'to': previous})
    return proposal


def verify_deployments(now=None):
    """A QA run after each deployment or rollback; its result is kept on the proposal."""
    now = now or timezone.now()
    done = 0
    for proposal in ChangeProposal.objects.filter(status__in=[ChangeProposal.Status.DEPLOYED, ChangeProposal.Status.ROLLED_BACK]):
        payload = proposal.payload or {}
        due = parse_datetime(payload['verifyAfter']) if payload.get('verifyAfter') else None
        verified = payload.get('verification') or {}
        if not due or due > now or (verified.get('at') and parse_datetime(verified['at']) >= due):
            continue
        run = run_checks('deploy')
        proposal.payload = {**payload, 'verification': {'state': run.state, 'at': now.isoformat(), 'run': str(run.id)}}
        proposal.save(update_fields=['payload', 'updated_at'])
        done += 1
    return done


def scheduled(now=None):
    """The agent's share of the scheduler pass (dealhack.tasks.run_due)."""
    now = now or timezone.now()
    run_daily(now)
    collect_incidents(now)
    for incident in Incident.objects.filter(status='open').order_by('-occurrences')[:MAX_DIAGNOSES]:
        diagnose(incident, now)
    verify_deployments(now)
