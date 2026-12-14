"""Buyer Q&A pack (prototype renderQna): questions buyers ask and the broker's fact-checked answers.

The broker writes the answers, or asks the AI to draft the empty ones from the approved CIM (collateral.qa_writer). Each
answer is "Needs fact check" until the broker marks it verified. An AI-drafted answer carries `source` (shown as an "AI
draft" label) until its text changes; only the drafter sets it, never the page. Approval needs every answer verified
and the anonymity scan clean (company, website, owner and the deal's anonymity terms), then freezes the version and
produces a Word document. Editing after approval starts a new version.
"""
import io

from django.db import transaction
from django.utils import timezone
from docx import Document
from docx.shared import Pt

from deals.storage import store_bytes

from . import listing_rules
from .models import BuyerQaPack

MAX_ITEMS = 60
STATUSES = ('needs_check', 'verified')
DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


class QaError(ValueError):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def latest(deal):
    return deal.buyer_qa_packs.order_by('-number').first()


def clean_items(data):
    items = data.get('items') if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise QaError('items must be a list')
    if len(items) > MAX_ITEMS:
        raise QaError(f'A Q&A pack holds at most {MAX_ITEMS} questions')
    cleaned = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise QaError(f'Item {n} must be an object')
        question = ' '.join(str(item.get('question') or '').split())[:1000]
        answer = str(item.get('answer') or '').replace('\r\n', '\n').strip()[:6000]
        if not question:
            raise QaError(f'Question {n} is empty')
        status = item.get('status') if item.get('status') in STATUSES else 'needs_check'
        if not answer:
            status = 'needs_check'
        cleaned.append({'question': question, 'answer': answer, 'status': status})
    return cleaned


def issues(deal, items):
    """[(blocking, message)] for a pack."""
    found = []
    if not items:
        found.append((True, 'Add at least one question'))
    for n, item in enumerate(items, start=1):
        if not item['answer']:
            found.append((True, f'Question {n} has no answer'))
        elif item['status'] != 'verified':
            found.append((True, f'Question {n}: answer needs a fact check'))
        leaks = listing_rules._leaks(deal, f"{item['question']}\n{item['answer']}")
        if leaks:
            found.append((True, f'Question {n} is not anonymous: contains {", ".join(leaks)}'))
    return found


@transaction.atomic
def save(deal, data):
    """An item keeps its "AI draft" label (set by fill_answers) only while its question and answer are exactly as last
    saved with it; the label cannot be set from the page."""
    items = clean_items(data)
    pack = deal.buyer_qa_packs.select_for_update().order_by('-number').first()
    labelled = {(i['question'], i['answer']): i['source'] for i in (pack.items if pack else []) if i.get('source')}
    for item in items:
        source = labelled.get((item['question'], item['answer']))
        if source and item['answer']:
            item['source'] = source
    if pack is None or pack.approved_at:
        pack = BuyerQaPack.objects.create(deal=deal, number=(pack.number + 1) if pack else 1, items=items)
    else:
        pack.items = items
        pack.save(update_fields=['items', 'updated_at'])
    return pack


@transaction.atomic
def fill_answers(deal, answers, source):
    """Put AI answers [(question, answer)] into the latest draft pack, each only into a question that is still there
    with no answer: what the broker saved while the AI was working is never overwritten, and a question deleted
    meanwhile is not brought back. Returns (pack, number of answers filled)."""
    pack = deal.buyer_qa_packs.select_for_update().order_by('-number').first()
    if pack is None or pack.approved_at:
        return pack, 0
    items, filled = [dict(item) for item in pack.items], 0
    for question, answer in answers:
        item = next((i for i in items if i['question'] == question and not i['answer']), None)
        if item is not None and answer:
            item.update(answer=answer, status='needs_check', source=source)
            filled += 1
    if filled:
        pack.items = items
        pack.save(update_fields=['items', 'updated_at'])
    return pack, filled


def build_docx(deal, pack):
    doc = Document()
    style = doc.styles['Normal']
    style.font.name, style.font.size = 'Calibri', Pt(11)
    doc.add_heading(f'Buyer Q&A: {deal.code_name or deal.code}', level=1)
    doc.add_paragraph(f'{deal.organization.name} · Version {pack.number} · Approved {pack.approved_at:%B %d, %Y}')
    for n, item in enumerate(pack.items, start=1):
        doc.add_heading(f'{n}. {item["question"]}', level=3)
        for paragraph in item['answer'].split('\n\n'):
            doc.add_paragraph(paragraph.strip())
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


@transaction.atomic
def approve(deal, user):
    pack = deal.buyer_qa_packs.select_for_update().order_by('-number').first()
    if pack is None:
        raise QaError('Save the Q&A pack before approving it', status=409)
    if pack.approved_at:
        raise QaError(f'Version {pack.number} is already approved', status=409)
    problems = [m for blocking, m in issues(deal, pack.items) if blocking]
    if problems:
        raise QaError('Resolve before approval: ' + ' · '.join(problems), status=409, issues=problems)
    pack.approved_at = timezone.now()
    pack.file = store_bytes(deal, build_docx(deal, pack), f'{deal.code}_Buyer_QA_v{pack.number}.docx', 'qa_pack', DOCX_MIME, user)
    pack.save()
    return pack


def serialize(deal):
    pack = latest(deal)
    approved = deal.buyer_qa_packs.filter(approved_at__isnull=False).order_by('-number').first()
    items = pack.items if pack else []
    return {'number': pack.number if pack else 0, 'items': items,
            'status': 'approved' if pack and pack.approved_at else ('draft' if pack else 'not started'),
            'issues': [] if pack and pack.approved_at else [m for _, m in issues(deal, items)] if pack else [],
            'approved': {'number': approved.number, 'at': approved.approved_at.isoformat(),
                         'fileId': str(approved.file_id) if approved.file_id else None} if approved else None}
