"""Browser end-to-end test of the broker's whole flow (Jason's workflow email, Steps 1-6), on a throwaway database.

    .venv/Scripts/python.exe e2e/run.py            (Windows; .venv/bin/python on Linux/macOS)
    .venv/Scripts/python.exe e2e/run.py --keep     (leave the database and servers' files for a look afterwards)

What it does:
  1. creates the PostgreSQL database dealhack_e2e_demo (same server and login as the development database, read from
     the project's .env by Django settings; nothing is printed), migrates it and seeds fictional accounts on
     .example addresses (seed_demo --no-deals);
  2. starts the backend (127.0.0.1:8011) with the mock AI provider, jobs in-process, and emails saved as files in
     e2e/out/mail (EMAIL_DELIVERS=1, so the app shows them as accepted; nothing leaves the machine), and the app on
     127.0.0.1:5181 (legacy_react_client/vite.e2e.config.js);
  3. runs e2e/flow.mjs in headless Chrome: the broker creates a deal, edits and sends the interview, the client
     answers it and presses FINISH DOCUMENT, the broker approves the financials and the CIM, approves the AI listing
     content (which reserves the email blast and sends the admin package), then relaunches the deal;
  4. checks the saved emails: the seller invite, the Listing Info for Admin (admins and owner, broker in copy, DOCX
     attached, the copy text and the links) and the second "(Relaunch)" package;
  5. stops the servers and drops the database (unless --keep).

Needs: PostgreSQL (the development login may create databases), Node 20+, Google Chrome (CHROME_PATH to override),
LibreOffice for the CIM render (SOFFICE_PATH if not on PATH), `npm install` done in legacy_react_client.
Screenshots and saved emails go to e2e/out/ (git-ignored). Exit code 0 only when every check passed.
"""
import argparse
import email
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email import policy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND, CLIENT, HERE = ROOT / 'backend', ROOT / 'legacy_react_client', Path(__file__).resolve().parent
OUT = HERE / 'out'
DB = 'dealhack_e2e_demo'  # must contain "demo": seed_demo refuses any other database
API_PORT, WEB_PORT = int(os.environ.get('E2E_API_PORT', 8011)), int(os.environ.get('E2E_WEB_PORT', 5181))
APP = f'http://127.0.0.1:{WEB_PORT}'
# Fictional accounts created by seed_demo (backend/dealhack/management/commands/seed_demo.py, PEOPLE).
BROKER = 'daniel.reyes@dealhack-demo.example.com'
ADMIN = 'admin.websiteclosers@dealhack-demo.example.com'
OWNER = 'owner@dealhack-demo.example.com'
PYTHON = sys.executable

failures = []


def check(label, ok, detail=''):
    if not ok:
        failures.append(label)
    print(f"{'PASS' if ok else 'FAIL'}  {label}{'  -- ' + detail if detail else ''}", flush=True)


def backend_env():
    env = dict(os.environ)
    env.update({
        'POSTGRES_DB': DB, 'PRIVATE_MEDIA_ROOT': str(OUT / 'media'), 'DJANGO_DEBUG': '1',
        'DJANGO_ALLOWED_HOSTS': '127.0.0.1,localhost', 'DJANGO_CSRF_TRUSTED_ORIGINS': APP, 'FRONTEND_ORIGIN': APP,
        # Mock AI only: no external AI service, whatever the project's .env says (settings read .env with setdefault).
        'AI_PROVIDERS_ENABLED': 'mock', 'GROQ_API_KEY': '', 'ANTHROPIC_API_KEY': '', 'AI_RESEARCH': '0',
        'CIM_AUTO_PICTURES': '0', 'CIM_WEBSITE_PICTURES': '0', 'UNSPLASH_ACCESS_KEY': '',  # no outside photo service from a test run
        'JOBS_INLINE': '1', 'JOBS_INLINE_BACKGROUND': '1', 'CIM_AUTODRAFT': '1', 'LISTING_AUTODRAFT': '1',
        'RUN_SCHEDULER': '0', 'EMAIL_BACKEND': 'django.core.mail.backends.filebased.EmailBackend',
        'EMAIL_FILE_PATH': str(OUT / 'mail'), 'EMAIL_DELIVERS': '1', 'PYTHONIOENCODING': 'utf-8',
    })
    return env


def database(action):
    """Create or drop the throwaway database with the development login (read by Django settings, never printed)."""
    code = (
        'import os,sys;sys.path.insert(0,os.getcwd());os.environ["DJANGO_SETTINGS_MODULE"]="config.settings";'
        'import django;django.setup();from django.conf import settings;import psycopg;'
        'd=settings.DATABASES["default"];assert d["NAME"]==%r;'
        'c=psycopg.connect(dbname="postgres",user=d["USER"],password=d["PASSWORD"],host=d["HOST"],port=d["PORT"],autocommit=True);'
        'c.execute("DROP DATABASE IF EXISTS %s WITH (FORCE)");%s c.close()'
    ) % (DB, DB, f'c.execute("CREATE DATABASE {DB}");' if action == 'create' else '')
    subprocess.run([PYTHON, '-c', code], cwd=BACKEND, env=backend_env(), check=True)


def libreoffice_found():
    """Ask the backend itself (collateral.render.soffice_path), which also looks in the standard install folders."""
    code = ('import os,sys;sys.path.insert(0,os.getcwd());os.environ["DJANGO_SETTINGS_MODULE"]="config.settings";'
            'import django;django.setup();from collateral.render import soffice_path;sys.exit(0 if soffice_path() else 1)')
    return subprocess.run([PYTHON, '-c', code], cwd=BACKEND, env=backend_env()).returncode == 0


def manage(*args, quiet=True):
    subprocess.run([PYTHON, 'manage.py', *args], cwd=BACKEND, env=backend_env(), check=True,
                   stdout=subprocess.DEVNULL if quiet else None)


def start(cmd, cwd, env, log):
    kwargs = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, **kwargs)


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        os.killpg(proc.pid, signal.SIGTERM)


def wait_for(url, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=3)
            return True
        except urllib.error.HTTPError:
            return True  # any HTTP answer means the server is up
        except OSError:
            time.sleep(0.5)
    return False


def saved_emails():
    """The emails the file backend saved: one message per block, blocks separated by a line of 79 dashes."""
    found = []
    for path in sorted((OUT / 'mail').glob('*.log'), key=lambda p: p.stat().st_mtime):
        for block in re.split(rb'\r?\n-{79}\r?\n', path.read_bytes()):
            if block.strip():
                found.append(email.message_from_bytes(block.strip(), policy=policy.default))
    return found


def html_of(message):
    part = message.get_body(preferencelist=('html', 'plain'))
    return part.get_content() if part else ''


def attachments(message):
    return [part.get_filename() for part in message.iter_attachments()]


def check_emails(flow):
    messages = saved_emails()
    subjects = [str(m['subject']) for m in messages]
    invite = [m for m in messages if flow['sellerEmail'] in str(m['to'])]
    check('the client received the interview link', bool(invite) and any(flow['dealId'] in html_of(m) or '/seller/' in html_of(m) for m in invite))
    admin = [m for m in messages if str(m['subject']).startswith('Listing Info for Admin')]
    first = [m for m in admin if '(Relaunch)' not in str(m['subject'])]
    check('APPROVE LISTING CONTENT sent the Listing Info for Admin', bool(first), ' | '.join(subjects))
    if first:
        m = first[0]
        to = [a.strip() for a in str(m['to']).split(',')]
        check('it went to the brand admin and the owner', to == [ADMIN, OWNER], str(m['to']))
        check('the broker is in copy', BROKER in str(m['cc'] or ''), str(m['cc']))
        names = attachments(m)
        check('the Listing Info for Admin form is attached as Word', any(n and n.endswith('_Listing_Info_for_Admin_launch0.docx') for n in names), str(names))
        html = html_of(m)
        check('the email carries the approved Marketplace Content', flow['marketplaceStart'] in html, flow['marketplaceStart'])
        for step in (2, 3, 5):
            check(f'it links to Step {step}', f"{APP}/deals/{flow['dealId']}?step={step}" in html)
        check('the blast date is in it', flow['blastShort'] in html, flow['blastShort'])
    relaunch = [m for m in admin if '(Relaunch)' in str(m['subject'])]
    check('the relaunch sent a second package marked (Relaunch)', bool(relaunch), ' | '.join(subjects))
    if relaunch:
        m = relaunch[-1]
        check('the relaunch package carries the reworded copy', flow['relaunchStart'] in html_of(m))
        check('the relaunch form is attached', any(n and n.endswith('_launch1.docx') for n in attachments(m)), str(attachments(m)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--keep', action='store_true', help='keep the database and e2e/out for a look afterwards')
    args = parser.parse_args()
    if os.path.exists(OUT):
        shutil.rmtree(OUT, ignore_errors=True)
    for folder in ('media', 'mail', 'shots', 'logs'):
        (OUT / folder).mkdir(parents=True, exist_ok=True)
    if not (CLIENT / 'node_modules').exists():
        sys.exit('Run npm install in legacy_react_client first.')
    if not libreoffice_found():
        print('Note: the backend cannot find LibreOffice (soffice); the CIM render will fail. Install it or set SOFFICE_PATH.')

    password = secrets.token_urlsafe(18)  # one run only; never printed
    backend = web = None
    try:
        print(f'Creating {DB} …', flush=True)
        database('create')
        manage('migrate', '--noinput')
        manage('seed_demo', '--no-deals', f'--password={password}')  # a password may start with '-'
        env = backend_env()
        backend = start([PYTHON, 'manage.py', 'runserver', f'127.0.0.1:{API_PORT}', '--noreload'], BACKEND, env,
                        open(OUT / 'logs' / 'backend.log', 'w'))
        web_env = {**os.environ, 'E2E_WEB_PORT': str(WEB_PORT), 'E2E_API_PORT': str(API_PORT),
                   'E2E_VITE_CACHE': str(OUT / '.vite-cache')}
        npx = 'npx.cmd' if os.name == 'nt' else 'npx'
        web = start([npx, 'vite', '--config', 'vite.e2e.config.js'], CLIENT, web_env, open(OUT / 'logs' / 'vite.log', 'w'))
        if not (wait_for(f'http://127.0.0.1:{API_PORT}/api/auth/me') and wait_for(APP, 300)):  # a busy machine can take minutes to start Vite
            sys.exit('The servers did not start; see e2e/out/logs.')
        flow_env = {**os.environ, 'E2E_APP': APP, 'E2E_OUT': str(OUT), 'E2E_FIXTURES': str(HERE / 'fixtures'),
                    'E2E_BROKER': BROKER, 'E2E_ADMIN': ADMIN, 'E2E_PASSWORD': password}
        result = subprocess.run(['node', str(HERE / 'flow.mjs')], cwd=HERE, env=flow_env)
        if result.returncode != 0:
            failures.append('browser flow')
        flow_file = OUT / 'flow.json'
        if flow_file.exists():
            check_emails(json.loads(flow_file.read_text(encoding='utf-8')))
        else:
            check('the browser flow reached the admin step', False, 'no e2e/out/flow.json')
    finally:
        stop(web)
        stop(backend)
        if not args.keep:
            time.sleep(1)
            try:
                database('drop')
            except subprocess.CalledProcessError:
                print(f'Could not drop {DB}; drop it by hand.')
    print('\nALL PASSED' if not failures else f'\n{len(failures)} FAILED: ' + '; '.join(failures))
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
