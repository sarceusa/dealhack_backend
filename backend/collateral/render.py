"""PPTX -> PDF with LibreOffice (headless), then PDF pages -> PNG with PyMuPDF for page-level inspection."""
import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from django.conf import settings


class RenderUnavailable(Exception):
    pass


def soffice_path():
    configured = getattr(settings, 'SOFFICE_PATH', '')
    for candidate in (configured, shutil.which('soffice'), shutil.which('soffice.exe'),
                      r'C:\Program Files\LibreOffice\program\soffice.exe',
                      os.path.expandvars(r'%LOCALAPPDATA%\Programs\LibreOffice\program\soffice.exe'),
                      '/usr/bin/soffice', '/Applications/LibreOffice.app/Contents/MacOS/soffice'):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


PROFILE_SLOTS = 4  # concurrent conversions; each slot keeps a warm LibreOffice profile (first use ~1 min, then seconds)


@contextlib.contextmanager
def _profile():
    """Lock one reusable profile directory. A profile cannot be shared by two running soffice processes."""
    root = Path(getattr(settings, 'SOFFICE_PROFILE_ROOT', '') or Path(tempfile.gettempdir()) / 'dealhack-libreoffice')
    root.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 600
    while True:
        for slot in range(PROFILE_SLOTS):
            handle = open(root / f'profile-{slot}.lock', 'a+b')
            try:
                _lock(handle)
            except OSError:
                handle.close()
                continue
            try:
                yield (root / f'profile-{slot}').as_uri()
            finally:
                _unlock(handle)
                handle.close()
            return
        if time.monotonic() > deadline:
            raise RenderUnavailable('All LibreOffice render slots are busy; try again shortly.')
        time.sleep(1)


def _lock(handle):
    if os.name == 'nt':
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle):
    if os.name == 'nt':
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _kill_tree(process):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)], capture_output=True)
    else:
        process.kill()
    process.wait()


def pptx_to_pdf(pptx_bytes, timeout=300):
    return to_pdf(pptx_bytes, '.pptx', timeout)


def to_pdf(data, suffix, timeout=300):
    """An office document (.pptx, .docx) converted to PDF by LibreOffice."""
    binary = soffice_path()
    if not binary:
        raise RenderUnavailable('LibreOffice is not installed on this server, so the PDF and page images cannot be rendered.')
    with tempfile.TemporaryDirectory() as work, _profile() as profile:
        source = Path(work) / f'deck{suffix}'
        source.write_bytes(data)
        process = subprocess.Popen([binary, f'-env:UserInstallation={profile}', '--headless', '--norestore',
                                    '--convert-to', 'pdf', '--outdir', work, str(source)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            _, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(process)  # soffice.exe starts soffice.bin; a survivor would hold the profile
            raise RuntimeError(f'LibreOffice did not finish within {timeout} seconds')
        output = Path(work) / 'deck.pdf'
        if process.returncode != 0 or not output.is_file():
            raise RuntimeError(f'LibreOffice did not produce a PDF (exit {process.returncode}): {stderr.decode(errors="replace")[:300]}')
        return output.read_bytes()


def pdf_to_pngs(pdf_bytes, dpi=110):
    import pymupdf

    images = []
    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as document:
        for page in document:
            images.append(page.get_pixmap(dpi=dpi).tobytes('png'))
    return images
