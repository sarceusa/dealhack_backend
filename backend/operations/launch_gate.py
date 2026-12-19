"""TST-04: the launch exit gate (D67). "No live declaration until functional, editorial, security, backup, delivery and
real-world workflows are independently verified."

Automatic checks read the live configuration and records (no test is run from here); the independent sign-offs are
recorded by the owner with a note naming the evidence. Declaring live is refused while any check fails or a sign-off
is missing; the declaration is audited and turns the "Development workspace" badge into "Live"."""
import csv
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone as dt_timezone
from email.utils import parseaddr
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .ai import PROVIDER_KEYS
from .models import AuditEvent, Job, LaunchGate

SIGNOFFS = ['security_review', 'editorial_acceptance', 'workflow_walkthrough']
SIGNOFF_LABELS = {
    'security_review': 'Independent security review',
    'editorial_acceptance': 'Editorial acceptance of a real CIM and listing',
    'workflow_walkthrough': 'Real-world workflow walkthrough on the deployed system (Steps 1-6)',
}
LEDGER = Path(settings.BASE_DIR).parent / 'docs' / 'REQUIREMENTS_LEDGER.csv'


def _check(key, label, ok, detail, warn=False):
    return {'key': key, 'label': label, 'state': 'ok' if ok else ('warn' if warn else 'fail'), 'detail': detail}


def _age_hours(path):
    if not path or not os.path.exists(path):
        return None
    at = datetime.fromtimestamp(os.path.getmtime(path), tz=dt_timezone.utc)
    return (timezone.now() - at).total_seconds() / 3600


def _requirements():
    if not LEDGER.exists():
        return _check('requirements', 'Requirements ledger verified', False, 'docs/REQUIREMENTS_LEDGER.csv not found')
    with LEDGER.open(encoding='utf-8') as f:
        rows = [r for r in csv.DictReader(f) if r.get('id')]
    open_rows = [r['id'] for r in rows if r.get('state') != 'Implemented+Tested']
    return _check('requirements', 'Requirements ledger verified', not open_rows,
                  f'{len(rows) - len(open_rows)} of {len(rows)} rows Implemented+Tested'
                  + (f'; open: {", ".join(open_rows[:12])}{"…" if len(open_rows) > 12 else ""}' if open_rows else ''))


def _email():
    label = 'Email delivery (verified sending domain)'
    backend = settings.EMAIL_BACKEND
    if not getattr(settings, 'EMAIL_DELIVERS', False):
        return _check('email', label, False, 'Emails are only saved, not sent (EMAIL_BACKEND)')
    domain = parseaddr(settings.DEFAULT_FROM_EMAIL)[1].rsplit('@', 1)[-1].lower()
    if domain in ('resend.dev', 'dealhack.local', 'example.com', 'localhost'):
        return _check('email', label, False, f'The sender uses a test domain ({domain}); use a verified domain')
    if backend.endswith('ResendEmailBackend'):
        request = urllib.request.Request(f"{settings.RESEND_API_BASE}/domains", headers={
            'Authorization': f'Bearer {settings.RESEND_API_KEY}', 'User-Agent': 'DealHack/1.0', 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                domains = json.loads(response.read() or b'{}').get('data') or []
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return _check('email', label, False, f'Resend could not be asked ({type(exc).__name__})')
        status = next((d.get('status') for d in domains if (d.get('name') or '').lower() == domain), None)
        return _check('email', label, status == 'verified',
                      f'{domain}: {status or "not added in Resend"}' + ('' if status == 'verified' else ' (add the DNS records Resend shows)'))
    return _check('email', label, settings.EMAIL_HOST not in ('', 'localhost'), f'SMTP via {settings.EMAIL_HOST}; sender domain {domain}')


def _ai():
    enabled = [p for p in settings.AI_PROVIDERS_ENABLED if p != 'mock' and p in PROVIDER_KEYS]
    keys = PROVIDER_KEYS
    missing = [p for p in enabled if not getattr(settings, keys.get(p, ''), '')]
    return _check('ai', 'AI providers configured', bool(enabled) and not missing,
                  f"Enabled: {', '.join(enabled) or 'mock only'}" + (f'; no key for {", ".join(missing)}' if missing else ''))


def automatic_checks():
    backup_age = _age_hours(getattr(settings, 'BACKUP_STATUS_FILE', '') or os.environ.get('BACKUP_STATUS_FILE', ''))
    drill_age = _age_hours(os.environ.get('RESTORE_DRILL_FILE', ''))
    failed = Job.objects.filter(status__in=[Job.Status.FAILED, Job.Status.BLOCKED],
                                updated_at__gte=timezone.now() - timedelta(hours=24)).count()
    hook = getattr(settings, 'FATHOM_WEBHOOK_BASE_URL', '') or ''
    return [
        _requirements(),
        _check('debug', 'Production settings (debug off, secret key set)', not settings.DEBUG and bool(settings.SECRET_KEY),
               'DEBUG is off' if not settings.DEBUG else 'DEBUG is on'),
        _ai(),
        _email(),
        _check('backup', 'Nightly backup recorded (26 h)', backup_age is not None and backup_age <= 26,
               'No backup recorded (BACKUP_STATUS_FILE)' if backup_age is None else f'Last backup {backup_age:.0f} h ago'),
        _check('restore', 'Restore drill recorded (35 days)', drill_age is not None and drill_age <= 35 * 24,
               'No restore drill recorded (RESTORE_DRILL_FILE)' if drill_age is None else f'Last drill {drill_age / 24:.0f} days ago'),
        _check('jobs', 'No failed work in the last 24 h', failed == 0, f'{failed} failed or blocked job(s)' if failed else 'None'),
        _check('fathom', 'Fathom webhook address (HTTPS)', hook.startswith('https://'),
               hook or 'FATHOM_WEBHOOK_BASE_URL not set: calls arrive by the 10-minute sync only', warn=True),
    ]


def gate():
    return LaunchGate.objects.order_by('created_at').first() or LaunchGate.objects.create()


def status():
    record = gate()
    checks = automatic_checks()
    signoffs = [{'key': k, 'label': SIGNOFF_LABELS[k], 'done': k in (record.signoffs or {}), **(record.signoffs or {}).get(k, {})}
                for k in SIGNOFFS]
    ready = all(c['state'] != 'fail' for c in checks) and all(s['done'] for s in signoffs)
    live = {'at': record.declared_at.isoformat(), 'by': record.declared_by.full_name if record.declared_by_id else ''} if record.declared_at else None
    return {'checks': checks, 'signoffs': signoffs, 'ready': ready, 'live': live, 'checkedAt': timezone.now().isoformat()}


def sign(user, key, note, withdraw=False):
    if key not in SIGNOFFS:
        raise ValueError('Unknown sign-off')
    with transaction.atomic():
        record = LaunchGate.objects.select_for_update().get(id=gate().id)
        signoffs = dict(record.signoffs or {})
        if withdraw:
            signoffs.pop(key, None)
        else:
            note = ' '.join(str(note or '').split())[:500]
            if not note:
                raise ValueError('Name the evidence (report, reviewer, date) in the note')
            signoffs[key] = {'by': user.full_name or user.email, 'at': timezone.now().isoformat(), 'note': note}
        record.signoffs = signoffs
        record.save(update_fields=['signoffs', 'updated_at'])
        AuditEvent.objects.create(actor=user, action='launch.signoff_withdrawn' if withdraw else 'launch.signed_off',
                                  object_type='launch_gate', object_id=str(record.id), data={'key': key, 'note': note if not withdraw else ''})


def declare(user):
    if not status()['ready']:
        raise PermissionError('Every check must pass and every sign-off be recorded before declaring live')
    with transaction.atomic():
        record = LaunchGate.objects.select_for_update().get(id=gate().id)
        record.declared_at, record.declared_by = timezone.now(), user
        record.save(update_fields=['declared_at', 'declared_by', 'updated_at'])
        AuditEvent.objects.create(actor=user, action='launch.declared_live', object_type='launch_gate', object_id=str(record.id),
                                  data={'signoffs': record.signoffs})


def workspace():
    live = LaunchGate.objects.filter(declared_at__isnull=False).exists()
    return {'live': live, 'label': 'Live' if live else 'Development workspace'}
