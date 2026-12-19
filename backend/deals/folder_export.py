"""A deal's folder as a ZIP (D75): the same tree the browser writes into the user's DealHack folder
(legacy_react_client/src/lib/localFolder.js; keep the two in step):

    <Brand>/<Code Company>/01 Calls (Fathom) ... 09 Voice notes/<file>

Calls and first-call notes are Markdown text; the interview is its Word file; other files are read from private storage.
"""
import io
import re
import zipfile

from .models import StoredFile
from .storage import file_path

RESERVED = re.compile(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])$', re.I)
SUBFOLDERS = [  # (key, folder name, folder sections of api.fathom_views.FOLDER_SECTIONS)
    ('calls', '01 Calls (Fathom)', ['first_call']), ('interview', '02 Seller interview', ['interview']),
    ('cim', '03 CIM', ['cim']), ('listing', '04 Listing', ['listing']), ('financial', '05 Financials', ['financial']),
    ('supporting', '06 Documents', ['supporting']), ('image', '07 Pictures', ['image']), ('qa', '08 Buyer Q&A', ['qa']),
    ('voice', '09 Voice notes', ['voice']),
]


def safe_name(text, limit=80):
    name = re.sub(r'\s+', ' ', re.sub(r'[<>:"/\\|?*\x00-\x1f]+', ' ', str(text or ''))).strip()
    if len(name) > limit:
        name = name[:limit].strip()
    name = re.sub(r'[. ]+$', '', name)
    if not name:
        return 'Untitled'
    return f'{name}_' if RESERVED.match(name) else name


def _call_text(c):
    lines = [f"# {c['title']}", '', f"Date: {c['startedAt'][:10]}" if c.get('startedAt') else '',
             'People: ' + ', '.join(f"{p['name']} <{p['email']}>" if p.get('name') else p['email'] for p in c.get('externals') or [])
             if c.get('externals') else '', f"Fathom recording: {c['shareUrl']}" if c.get('shareUrl') else '', '', '## Summary', '',
             c.get('summary') or 'No summary from Fathom yet.', '']
    out = []
    for i, line in enumerate(lines):
        if line != '' or (out and out[-1] != ''):
            out.append(line)
    return '\n'.join(out) + ('\n' if out and out[-1] != '' else '')


def _note_text(n):
    return '\n'.join(x for x in [f"# {n['name']}", '', f"Link: {n['link']}" if n.get('link') else '', n.get('text') or '', ''] if x) + '\n'


def plan(payload):
    """[(folder, name, source)] for a folder payload (api.fathom_views.folder_payload); the same name twice gets " (2)"."""
    out = []
    sections = {s['key']: s['files'] for s in payload['sections']}

    def add(folder, name, source):
        taken = {n.lower() for f, n, _ in out if f == folder}
        clean = safe_name(name, 120)
        stem, dot, ext = clean.rpartition('.')
        stem, ext = (stem, '.' + ext) if dot and stem else (clean, '')
        n = 2
        while clean.lower() in taken:
            clean = f'{stem} ({n}){ext}'
            n += 1
        out.append((folder, clean, source))

    for key, folder, keys in SUBFOLDERS:
        if key == 'calls':
            for c in payload['calls']:
                add(folder, f"{c['startedAt'][:10] + ' ' if c.get('startedAt') else ''}{c['title']}.md", ('text', _call_text(c)))
            for n in payload['notes']:
                add(folder, f"{n['name']}.md", ('text', _note_text(n)))
        if key == 'interview' and payload.get('interview'):
            add(folder, f"Seller Interview v{payload['interview']['version']}.docx", ('interview', None))
        for k in keys:
            for f in sections.get(k, []):
                add(folder, f['name'], ('file', f['_id']))
    return out


def folder_zip(deal, payload):
    """(zip bytes, file name) of the deal's folder."""
    from interviews.docx_io import export_interview

    base = f"{safe_name(deal.organization.name)}/{safe_name(f'{deal.code} {deal.company_name}')}/"
    files = {str(f.id): f for f in StoredFile.objects.filter(deal=deal, deleted_at__isnull=True, storage_key__isnull=False)}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for _, folder, _ in SUBFOLDERS:
            archive.writestr(base + folder + '/', b'')
        for folder, name, (kind, value) in plan(payload):
            path = base + folder + '/' + name
            if kind == 'text':
                archive.writestr(path, value.encode())
            elif kind == 'interview':
                archive.writestr(path, export_interview(deal.interviews.order_by('-created_at').first()))
            elif value in files and file_path(files[value]).is_file():
                archive.write(file_path(files[value]), path)
    return buffer.getvalue(), f"{safe_name(f'{deal.code} {deal.company_name}')}.zip".replace('"', '')
