FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# LibreOffice Impress renders the CIM (PPTX -> PDF); DejaVu fonts keep the layout stable without system fonts.

ENV SOFFICE_PATH=/usr/bin/soffice
WORKDIR /app
RUN useradd -r -u 10001 -m appuser
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY fixtures ./fixtures
RUN mkdir -p /app/private_media && chown -R appuser:appuser /app
USER appuser
WORKDIR /app/backend
EXPOSE 8000
# Hosted platforms (Railway) set $PORT; migrations run before the web server starts. docker-compose overrides this
# command for the local web, worker and scheduler services.
COPY docs/DECISION_LOG.md docs/REQUIREMENTS_LEDGER.csv /app/docs/

CMD ["gunicorn", "config.wsgi:application", "-b", "0.0.0.0:8000", "-w", "2", "--access-logfile", "-"]
# Switch to root to install system packages
USER root

# Install LibreOffice and PDF rendering utilities
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    libreoffice-impress \
    libreoffice-writer \
    poppler-utils \
    fonts-liberation \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install required CIM rendering fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
    fontconfig \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*
    
RUN fc-match -f '%{family}' Carlito | grep -qi 'Carlito' && \
    fc-match -f '%{family}' Caladea | grep -qi 'Caladea'    

# Switch back to the application user
USER appuser