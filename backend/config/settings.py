import os
from pathlib import Path
BASE_DIR=Path(__file__).resolve().parent.parent
# Local convenience: read KEY=VALUE lines from the project-root .env file.
# Variables already set in the environment (Docker, systemd) always win.
_env_file=BASE_DIR.parent/'.env'
if _env_file.is_file():
    for _line in _env_file.read_text(encoding='utf-8').splitlines():
        _line=_line.strip()
        if _line and not _line.startswith('#') and '=' in _line:
            _key,_value=_line.split('=',1)
            os.environ.setdefault(_key.strip(),_value.strip())
DEBUG=os.environ.get('DJANGO_DEBUG')=='1'
SECRET_KEY=os.environ.get('DJANGO_SECRET_KEY','')
if not SECRET_KEY or SECRET_KEY.startswith('REPLACE'):
    if not DEBUG: raise RuntimeError('Production requires a unique DJANGO_SECRET_KEY')
    SECRET_KEY='LOCAL_DEVELOPMENT_ONLY_DO_NOT_USE_ON_SERVER'
ALLOWED_HOSTS=[x.strip() for x in os.environ.get('DJANGO_ALLOWED_HOSTS','127.0.0.1,localhost').split(',') if x.strip()]
CSRF_TRUSTED_ORIGINS=[x.strip() for x in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS','').split(',') if x.strip()]
if DEBUG:
    # The React dev server (Vite) proxies /api to Django from this origin.
    CSRF_TRUSTED_ORIGINS+=['http://localhost:5173','http://127.0.0.1:5173']
INSTALLED_APPS=['django.contrib.admin','django.contrib.auth','django.contrib.contenttypes','django.contrib.sessions','django.contrib.messages','django.contrib.staticfiles','dealhack','accounts','deals','interviews','collateral','operations','api']
AUTH_USER_MODEL='accounts.User'
MIDDLEWARE=['django.middleware.security.SecurityMiddleware','django.contrib.sessions.middleware.SessionMiddleware','django.middleware.common.CommonMiddleware','django.middleware.csrf.CsrfViewMiddleware','django.contrib.auth.middleware.AuthenticationMiddleware','django.contrib.messages.middleware.MessageMiddleware','django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF='config.urls'
TEMPLATES=[{'BACKEND':'django.template.backends.django.DjangoTemplates','DIRS':[BASE_DIR/'templates'],'APP_DIRS':True,'OPTIONS':{'context_processors':['django.template.context_processors.debug','django.template.context_processors.request','django.contrib.auth.context_processors.auth','django.contrib.messages.context_processors.messages']}}]
WSGI_APPLICATION='config.wsgi.application'
ASGI_APPLICATION='config.asgi.application'
DATABASES={'default':{'ENGINE':'django.db.backends.postgresql','NAME':os.environ.get('POSTGRES_DB','dealhack_dev'),'USER':os.environ.get('POSTGRES_USER','dealhack_dev'),'PASSWORD':os.environ.get('POSTGRES_PASSWORD',''),'HOST':os.environ.get('POSTGRES_HOST','127.0.0.1'),'PORT':os.environ.get('POSTGRES_PORT','5432'),'CONN_MAX_AGE':60}}
AUTH_PASSWORD_VALIDATORS=[{'NAME':'django.contrib.auth.password_validation.MinimumLengthValidator','OPTIONS':{'min_length':12}},{'NAME':'django.contrib.auth.password_validation.CommonPasswordValidator'},{'NAME':'django.contrib.auth.password_validation.NumericPasswordValidator'}]
LANGUAGE_CODE='en-us'; TIME_ZONE='UTC'; USE_TZ=True
STATIC_URL='/static/'; STATIC_ROOT=BASE_DIR/'staticfiles'
PRIVATE_MEDIA_ROOT=Path(os.environ.get('PRIVATE_MEDIA_ROOT',str(BASE_DIR/'private_media')))
DEFAULT_AUTO_FIELD='django.db.models.BigAutoField'
SESSION_COOKIE_HTTPONLY=True; SESSION_COOKIE_SAMESITE='Lax'
CSRF_COOKIE_SAMESITE='Lax'
SECURE_SSL_REDIRECT=os.environ.get('DJANGO_SECURE_SSL_REDIRECT')=='1'
SECURE_REDIRECT_EXEMPT=[r'^healthz/$']  # the platform's health check calls it over plain HTTP
SESSION_COOKIE_SECURE=not DEBUG
CSRF_COOKIE_SECURE=not DEBUG
SECURE_HSTS_SECONDS=31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS=not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF=True
X_FRAME_OPTIONS='DENY'
SECURE_REFERRER_POLICY='strict-origin-when-cross-origin'
CELERY_BROKER_URL=os.environ.get('REDIS_URL','redis://localhost:6379/0')
CELERY_TASK_ACKS_LATE=True
CELERY_TASK_REJECT_ON_WORKER_LOST=True
CELERY_WORKER_PREFETCH_MULTIPLIER=1

# Set only when TLS is terminated by the isolated, trusted local Nginx proxy.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO','https')

import sys as _sys
if 'test' in _sys.argv:
    # Tests only: a fast hasher (production keeps Django's default PBKDF2).
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher']

# ---- Email (provider-independent outbox; set EMAIL_BACKEND/SMTP vars when the client picks a provider) ----
EMAIL_BACKEND=os.environ.get('EMAIL_BACKEND','django.core.mail.backends.filebased.EmailBackend' if DEBUG else 'django.core.mail.backends.smtp.EmailBackend')
EMAIL_FILE_PATH=os.environ.get('EMAIL_FILE_PATH',str(PRIVATE_MEDIA_ROOT/'outbox'))
# False when the backend emails no one (the development file outbox, memory, console, dummy): the app then never says
# an email was sent, only that it was saved. EMAIL_DELIVERS=1/0 overrides it.
EMAIL_DELIVERS=os.environ.get('EMAIL_DELIVERS','')=='1' if os.environ.get('EMAIL_DELIVERS') else not any(
    f'.backends.{name}.' in EMAIL_BACKEND for name in ('filebased','locmem','console','dummy'))
EMAIL_HOST=os.environ.get('EMAIL_HOST','localhost')
EMAIL_PORT=int(os.environ.get('EMAIL_PORT','587'))
EMAIL_HOST_USER=os.environ.get('EMAIL_HOST_USER','')
EMAIL_HOST_PASSWORD=os.environ.get('EMAIL_HOST_PASSWORD','')
EMAIL_USE_TLS=os.environ.get('EMAIL_USE_TLS','1')=='1'
EMAIL_TIMEOUT=30
DEFAULT_FROM_EMAIL=os.environ.get('DEFAULT_FROM_EMAIL','DealHack <no-reply@dealhack.local>')
# Resend HTTPS API (D60): EMAIL_BACKEND=operations.email_backends.ResendEmailBackend; Railway Hobby blocks SMTP.
RESEND_API_KEY=os.environ.get('RESEND_API_KEY','').strip()
RESEND_API_BASE=os.environ.get('RESEND_API_BASE','https://api.resend.com').rstrip('/')
# Absolute origin of the React app, used in links sent by email (seller portal, approvals).
FRONTEND_ORIGIN=os.environ.get('FRONTEND_ORIGIN','http://localhost:5173').rstrip('/')
SELLER_LINK_DAYS=14
# Run background jobs in the request process (development without Redis, and tests).
JOBS_INLINE=os.environ.get('JOBS_INLINE','1' if DEBUG else '0')=='1'
# With JOBS_INLINE, slow jobs (LibreOffice rendering) run in a background thread so the request returns at once.
# Tests keep them synchronous.
JOBS_INLINE_BACKGROUND=os.environ.get('JOBS_INLINE_BACKGROUND','0' if 'test' in _sys.argv else '1')=='1'

# ---- MFA (TOTP). Secrets are encrypted at rest with this Fernet key (production must set it). ----
MFA_ENCRYPTION_KEY=os.environ.get('MFA_ENCRYPTION_KEY','')
if not MFA_ENCRYPTION_KEY and not DEBUG and 'test' not in _sys.argv:
    raise RuntimeError('Production requires MFA_ENCRYPTION_KEY')
MFA_ISSUER=os.environ.get('MFA_ISSUER','DealHack')
# Free stock photos (Unsplash, D52). The access key stays on the server; UNSPLASH_APP_NAME is the app's name on
# Unsplash, sent as utm_source on links back to Unsplash.
UNSPLASH_ACCESS_KEY=os.environ.get('UNSPLASH_ACCESS_KEY','').strip()
UNSPLASH_APP_NAME=os.environ.get('UNSPLASH_APP_NAME','dealhack').strip() or 'dealhack'
# Roles that must enrol in MFA before using the app (client decision pending): e.g. "owner,admin".
MFA_REQUIRED_ROLES=[x.strip() for x in os.environ.get('MFA_REQUIRED_ROLES','').split(',') if x.strip()]

# ---- AI providers. "mock" runs locally with no network; real providers need keys AND an approved AiModel row. ----
def ai_providers(raw, openai_key):
    """The AI services to use, from AI_PROVIDERS_ENABLED. A value inherited from the terminal that started the server
    wins over .env; when it names only retired or unknown services (such as "groq") while an OpenAI key is set, OpenAI
    is used, so a stale terminal can't switch the AI off. Without a key such a value stays, and the AI explains it."""
    names=[x.strip().lower() for x in (raw or '').split(',') if x.strip()]
    usable=[x for x in names if x in ('mock','anthropic','openai')]
    if usable:
        return usable
    if openai_key:
        return ['openai']
    return names or ['mock']
AI_PROVIDERS_ENABLED=ai_providers(os.environ.get('AI_PROVIDERS_ENABLED','mock'),os.environ.get('OPENAI_API_KEY','').strip())
if 'test' in _sys.argv:
    AI_PROVIDERS_ENABLED=['mock']  # tests never call an external AI service, whatever .env says
ANTHROPIC_API_KEY=os.environ.get('ANTHROPIC_API_KEY','')
# OpenAI is the only AI service (client's key; D53, D77). AI_PROVIDERS_ENABLED=openai ("mock" for development).
OPENAI_API_KEY=os.environ.get('OPENAI_API_KEY','').strip()
OPENAI_API_BASE=os.environ.get('OPENAI_API_BASE','https://api.openai.com/v1').rstrip('/')
# CIM pictures (D79): the CIM fills its empty picture slots once per deal (client pictures, then Unsplash, then an image
# generated with OPENAI_IMAGE_MODEL at about OPENAI_IMAGE_USD each).
CIM_AUTO_PICTURES=os.environ.get('CIM_AUTO_PICTURES','1')=='1'
# AI-generated pictures (cover and industry page only) are off unless the owner turns them on (D88).
CIM_GENERATE_PICTURES=os.environ.get('CIM_GENERATE_PICTURES','0')=='1'
# The company's own logo and pictures from its website when the broker uploaded none (D91); never during tests (no network).
CIM_WEBSITE_PICTURES=CIM_AUTO_PICTURES and os.environ.get('CIM_WEBSITE_PICTURES','1')=='1' and 'test' not in _sys.argv
OPENAI_IMAGE_MODEL=os.environ.get('OPENAI_IMAGE_MODEL','gpt-image-2').strip() or 'gpt-image-2'
OPENAI_IMAGE_USD=os.environ.get('OPENAI_IMAGE_USD','0.06')
# Voice notes (D64): transcription providers in order (OpenAI-compatible /audio/transcriptions); tests use 'mock'.
# Default: the real services, or the stand-in when only the mock AI is enabled (a machine without AI keys).
TRANSCRIBE_PROVIDERS=[x.strip() for x in os.environ.get('TRANSCRIBE_PROVIDERS','mock' if AI_PROVIDERS_ENABLED==['mock'] else 'openai').split(',') if x.strip()]
if 'test' in _sys.argv:
    TRANSCRIBE_PROVIDERS=['mock']  # tests never call a transcription service
# OPS-03/04/06 (D68): the QA and developer agent, and approval deployment through GitHub Actions.
QA_AGENT_ENABLED=os.environ.get('QA_AGENT_ENABLED','0' if 'test' in _sys.argv else '1')=='1'
DEV_AGENT_DAILY_USD=float(os.environ.get('DEV_AGENT_DAILY_USD','2'))
GITHUB_DEPLOY_TOKEN=os.environ.get('GITHUB_DEPLOY_TOKEN','').strip()
GITHUB_REPO=os.environ.get('GITHUB_REPO','').strip()
GITHUB_DEPLOY_REF=os.environ.get('GITHUB_DEPLOY_REF','main')
GITHUB_DEPLOY_WORKFLOW=os.environ.get('GITHUB_DEPLOY_WORKFLOW','deploy.yml')
RELEASE_SHA=os.environ.get('RELEASE_SHA','') or os.environ.get('RAILWAY_GIT_COMMIT_SHA','')
# Fathom (D54): each broker connects their own account. This server's public https address, for the webhook Fathom
# calls when a new call is ready (e.g. the Railway backend URL); empty: the scheduled sync imports new calls instead.
FATHOM_WEBHOOK_BASE_URL=os.environ.get('FATHOM_WEBHOOK_BASE_URL','').strip().rstrip('/')
# Calls a booking creates itself (D81). Zoom: the company's Zoom Server-to-Server OAuth app (an administrator sets it up
# once; meetings are made for each broker's Zoom user by email). Google Meet and Microsoft Teams: OAuth apps each broker
# connects their own account to in Preferences. Register the redirect URL <CALL_OAUTH_BASE_URL>/api/connections/<google|
# microsoft>/callback; the default goes through the web app's own address (its /api proxy).
ZOOM_ACCOUNT_ID=os.environ.get('ZOOM_ACCOUNT_ID','').strip()
ZOOM_CLIENT_ID=os.environ.get('ZOOM_CLIENT_ID','').strip()
ZOOM_CLIENT_SECRET=os.environ.get('ZOOM_CLIENT_SECRET','').strip()
GOOGLE_OAUTH_CLIENT_ID=os.environ.get('GOOGLE_OAUTH_CLIENT_ID','').strip()
GOOGLE_OAUTH_CLIENT_SECRET=os.environ.get('GOOGLE_OAUTH_CLIENT_SECRET','').strip()
MS_OAUTH_CLIENT_ID=os.environ.get('MS_OAUTH_CLIENT_ID','').strip()
MS_OAUTH_CLIENT_SECRET=os.environ.get('MS_OAUTH_CLIENT_SECRET','').strip()
MS_OAUTH_TENANT=os.environ.get('MS_OAUTH_TENANT','common').strip() or 'common'
CALL_OAUTH_BASE_URL=(os.environ.get('CALL_OAUTH_BASE_URL','').strip() or FRONTEND_ORIGIN).rstrip('/')
# D83: bookings need no link; DealHack makes the meeting. 1 lets a new booking carry a pasted link (emergencies).
ALLOW_PASTED_LINK=os.environ.get('ALLOW_PASTED_LINK','0')=='1'
FATHOM_API_BASE=os.environ.get('FATHOM_API_BASE','https://api.fathom.ai/external/v1').rstrip('/')
AI_TAILOR_INTERVIEWS=os.environ.get('AI_TAILOR_INTERVIEWS','1')=='1'
AI_PREFILL_INTERVIEWS=os.environ.get('AI_PREFILL_INTERVIEWS','1')=='1'
# Research when a deal is created (company website + industry web search); only with a real AI provider.
AI_RESEARCH=os.environ.get('AI_RESEARCH','1')=='1'
AI_MAX_ATTEMPTS=int(os.environ.get('AI_MAX_ATTEMPTS','3'))

# LibreOffice binary used to render PowerPoint to PDF (found on PATH or the default install folder when empty).
SOFFICE_PATH=os.environ.get('SOFFICE_PATH','')
SOFFICE_PROFILE_ROOT=os.environ.get('SOFFICE_PROFILE_ROOT','')
CIM_AUTODRAFT=os.environ.get('CIM_AUTODRAFT','1')=='1'  # queue the first CIM draft when interview + financials are approved
LISTING_AUTODRAFT=os.environ.get('LISTING_AUTODRAFT','1')=='1'  # write the first listing draft when the CIM is approved
BACKUP_STATUS_FILE=os.environ.get('BACKUP_STATUS_FILE','')  # deploy/backup.sh touches this file after a successful backup (System health)
