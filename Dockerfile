FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# LibreOffice Impress renders the CIM (PPTX -> PDF). The CIM is set in Calibri and Cambria; Carlito and Caladea have
# the same character widths, so the PDF breaks lines exactly as PowerPoint does. DejaVu covers other characters.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-impress fonts-dejavu-core fonts-crosextra-carlito \
    fonts-crosextra-caladea \
 && rm -rf /var/lib/apt/lists/*
ENV SOFFICE_PATH=/usr/bin/soffice
WORKDIR /app
RUN useradd -r -u 10001 -m appuser
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY fixtures ./fixtures
# The owner console shows these two (Client workflow rules, SOW requirements ledger). Only these: docs/ also holds the
# client's source material, which the server never reads.
COPY docs/DECISION_LOG.md docs/REQUIREMENTS_LEDGER.csv /app/docs/
RUN mkdir -p /app/private_media && chown -R appuser:appuser /app
USER appuser
WORKDIR /app/backend
EXPOSE 8000
# Hosted platforms (Railway) set $PORT; migrations run before the web server starts. docker-compose overrides this
# command for the local web, worker and scheduler services.
# Without a Celery beat (JOBS_INLINE), a background loop runs the periodic work every SCHEDULER_INTERVAL seconds:
# listing reminders and lost-job recovery (manage.py run_scheduled). RUN_SCHEDULER=0 turns it off.
CMD ["sh", "-c", "python manage.py migrate --noinput || exit 1; if [ \"${RUN_SCHEDULER:-1}\" = 1 ]; then (while true; do python manage.py run_scheduled || true; sleep \"${SCHEDULER_INTERVAL:-300}\"; done) & fi; exec gunicorn config.wsgi:application -b 0.0.0.0:${PORT:-8000} -w 2 --timeout 180 --access-logfile -"]
