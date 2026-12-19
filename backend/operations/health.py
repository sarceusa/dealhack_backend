"""System health checks (owner console > System health; the daily QA run, OPS-04)."""
import os
import time
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.utils import timezone

from .models import EmailMessage, Job


def _age(dt):
    return int((timezone.now() - dt).total_seconds()) if dt else None


def health_checks():
    """(worst state, checks): the System health checks, also run by the daily QA agent (operations.qa_agent)."""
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
    return worst, checks
