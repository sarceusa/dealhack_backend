"""Tables, charts and pictures the seller adds after a question (Track A4).

A block goes right after its question, after any block the seller already added there, in the question's section.
It remembers that question (settings.anchorId: the broker's editor keeps it there, see services._final_order) and who
added it (settings.addedBy = 'seller'). It is never required, takes no "Not applicable", and only the seller changes
or removes it, until the interview is submitted. The seller fills a table or chart like any other (seller answers).
"""
import uuid

from django.db import transaction
from django.db.models import F

from .blocks import CHART_TYPES
from .models import Interview, Question
from .services import bump, lock, set_picture

KINDS = ('table', 'chart', 'image')
NAMES = {'table': 'table', 'chart': 'chart', 'image': 'picture'}
DEFAULT_COLUMNS = {'table': ['Item', 'Details'], 'chart': ['Label', 'Value']}
MAX_BLOCKS = 30
MAX_CAPTION, MAX_COLUMNS, MAX_HEADING = 500, 8, 80


class BlockError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def added_by_seller(question):
    return (question.settings or {}).get('addedBy') == 'seller'


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def clean_caption(text):
    return ' '.join(str(text or '').split())[:MAX_CAPTION]


def clean_columns(columns, kind):
    if not isinstance(columns, list):
        raise BlockError('columns must be a list of headings')
    cleaned = [' '.join(str(c or '').split())[:MAX_HEADING] for c in columns][:MAX_COLUMNS]
    if not cleaned or not all(cleaned):
        raise BlockError('Give every column a heading')
    if kind == 'chart' and len(cleaned) < 2:
        raise BlockError('A chart needs a label column and at least one column of numbers')
    return cleaned


def check_add(interview, after, kind):
    """The question the block follows, or BlockError (before a picture is stored, and again under the lock)."""
    if kind not in KINDS:
        raise BlockError('Add a table, a chart or a picture')
    anchor_id = _uuid(after)
    anchor = interview.questions.filter(id=anchor_id).first() if anchor_id else None
    if anchor is None:
        raise BlockError('That question is not in this interview', status=404)
    if sum(1 for q in interview.questions.all() if added_by_seller(q)) >= MAX_BLOCKS:
        raise BlockError(f'You can add up to {MAX_BLOCKS} tables, charts and pictures', status=409)
    return anchor


def _touch(interview, note=None):
    """A seller change: the interview is in progress; a new or removed block also makes a new version."""
    status = Interview.Status.IN_PROGRESS if interview.status == Interview.Status.SENT else None
    if note:
        bump(interview, status=status, note=note)
    else:
        if status:
            interview.status = status
        interview.save(update_fields=['status', 'updated_at'])


@transaction.atomic
def add_block(interview, after, kind, text='', columns=None, chart_type=None, picture=None):
    lock(interview)
    anchor = check_add(interview, after, kind)
    if kind == 'image' and picture is None:
        raise BlockError('Choose the picture to add')
    rows = list(interview.questions.select_for_update().order_by('section_position', 'position'))
    last = anchor
    for row in rows[[r.id for r in rows].index(anchor.id) + 1:]:
        if not (added_by_seller(row) and (row.settings or {}).get('anchorId') == str(anchor.id)):
            break
        last = row
    Question.objects.filter(interview=interview, position__gt=last.position).update(position=F('position') + 1)
    settings = {'anchorId': str(anchor.id), 'addedBy': 'seller'}
    if kind == 'chart':
        settings['chartType'] = chart_type if chart_type in CHART_TYPES else 'bar'
    block = Question(interview=interview, section_title=anchor.section_title, section_position=anchor.section_position,
                     position=last.position + 1, prompt=clean_caption(text), kind=kind, is_required=False,
                     allow_na=False, settings=settings,
                     columns=(clean_columns(columns, kind) if columns is not None else DEFAULT_COLUMNS[kind])
                     if kind in DEFAULT_COLUMNS else [])
    if picture is not None:
        set_picture(block, picture)
    block.save()
    _touch(interview, f'The seller added a {NAMES[kind]}')
    return block


def _own(interview, block_id):
    block = interview.questions.select_for_update().filter(id=block_id).first()
    if block is None:
        raise BlockError('Not found in this interview', status=404)
    if not added_by_seller(block):
        raise BlockError('Only the tables, charts and pictures you added can be changed here', status=403)
    return block


@transaction.atomic
def change_block(interview, block_id, data):
    """{text?, columns?, chartType?} for a block the seller added."""
    lock(interview)
    block = _own(interview, block_id)
    if 'text' in data:
        block.prompt = clean_caption(data['text'])
    if 'columns' in data and block.kind in DEFAULT_COLUMNS:
        block.columns = clean_columns(data['columns'], block.kind)
    if 'chartType' in data and block.kind == 'chart':
        if data['chartType'] not in CHART_TYPES:
            raise BlockError('Choose a bar, line or pie chart')
        block.settings = {**(block.settings or {}), 'chartType': data['chartType']}
    block.save()
    _touch(interview)
    return block


@transaction.atomic
def remove_block(interview, block_id):
    """Delete a block the seller added; returns its picture (a StoredFile) or None, for the caller to tidy up."""
    lock(interview)
    block = _own(interview, block_id)
    picture = block.attachment if block.kind == 'image' else None
    kind = block.kind
    block.delete()
    _touch(interview, f'The seller removed a {NAMES.get(kind, "block")}')
    return picture
