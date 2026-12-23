"""Real text measurements for the slide layouts (D88): the width of each character comes from the font the slides are
rendered with, and lines are broken at words the way PowerPoint and LibreOffice break them, so a layout knows whether its
text fits instead of guessing from an average character.

Calibri and Carlito have the same widths, as do Arial and Liberation Sans, so a measurement on Windows and one on the
server agree. Without a font file (a machine with neither) an average width stands in."""
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

LEADING = 1.22  # the line height of Calibri and Carlito at single spacing, in ems (Arial's is a little less)
SAFETY = 1.015  # renderers place characters slightly differently; a line is counted as this much wider
AVERAGE = {'Calibri': 0.495, 'Arial': 0.55}
FILES = {'Calibri': ('calibri.ttf', 'Carlito-Regular.ttf'), 'Arial': ('arial.ttf', 'LiberationSans-Regular.ttf')}
BOLD = {'Calibri': ('calibrib.ttf', 'Carlito-Bold.ttf'), 'Arial': ('arialbd.ttf', 'LiberationSans-Bold.ttf')}
HEAVIER = {'Calibri': 1.035, 'Arial': 1.08}  # how much wider bold is, where its font file is missing
FOLDERS = ('C:/Windows/Fonts', '/usr/share/fonts/truetype/crosextra', '/usr/share/fonts/truetype/liberation',
           '/usr/share/fonts/truetype/liberation2', '/usr/share/fonts/truetype', '/usr/share/fonts')
_font = ContextVar('cim_font', default='Calibri')


def use_font(name):
    """Measure with this brand font from here on (in this request or job)."""
    _font.set(name if name in FILES else 'Calibri')


@lru_cache(maxsize=4)
def _face(name, bold=False):
    for folder in FOLDERS:
        for file in (BOLD if bold else FILES)[name]:
            path = Path(folder) / file
            if path.is_file():
                return ImageFont.truetype(str(path), 1000)
    return None


@lru_cache(maxsize=4096)
def _advance(name, character, bold=False):
    face = _face(name, bold)
    if face:
        return face.getlength(character) / 1000
    return _advance(name, character) * HEAVIER[name] if bold else AVERAGE[name]


def text_width(text, size, bold=False):
    """The width of one line of text in inches at `size` points."""
    name = _font.get()
    ems = sum(_advance(name, c, bool(bold)) for c in str(text))
    return ems * size / 72 * SAFETY


def line_count(text, width, size, bold=False):
    """How many lines the text takes in a box `width` inches wide inside its margins."""
    space, total = text_width(' ', size, bold), 0
    for part in str(text).split('\n'):
        used, lines = 0.0, 1
        for word in part.split():
            w = text_width(word, size, bold)
            while w > width:  # a word longer than the line (a web address) breaks inside
                lines += 0 if used == 0 else 1
                lines, w, used = lines + 1, w - width, 0.0
            if used and used + space + w > width:
                lines, used = lines + 1, w
            else:
                used += (space if used else 0) + w
        total += lines
    return max(total, 1)
