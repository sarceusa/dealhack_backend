"""A completed interview uploaded as a Word or PDF file: its answers merged into the interview's questions.

Used by the seller page ("Upload your completed Word or PDF") and by the broker when the seller sends the document
back by email. Only answers change: questions, sections, tables' columns and pictures stay as they are. Rows are
matched to questions as the Word round trip does (docx_io.match_rows). An answer from the seller's own document has a
source starting "Seller", so it can reach the CIM (collateral.composition.buyer_ready).
"""
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from .blocks import ANSWERABLE_KINDS, answerable, tabular
from .docx_io import as_chart_row, cell_answer, import_interview, match_rows, norm_text
from .models import Interview, Question
from .pdf_import import import_interview_pdf

MAX_BYTES = 10 * 1024 * 1024
MAX_ANSWER = 20000
FORMATS = ('.docx', '.pdf')


def read_rows(name, data):
    """The answerable rows of an uploaded workbook (.docx or .pdf). Raises ValueError with a plain message."""
    suffix = Path(name or '').suffix.lower()
    if suffix not in FORMATS:
        raise ValueError('Please upload the completed interview as a Word (.docx) or PDF file')
    if len(data) > MAX_BYTES:
        raise ValueError('The file is larger than 10 MB')
    rows = import_interview_pdf(data) if suffix == '.pdf' else import_interview(data)
    return [row for row in rows if answerable(row['kind'])]


def kind_label(name):
    return 'PDF' if Path(name or '').suffix.lower() == '.pdf' else 'Word'


def check_document(questions, rows, pdf=False):
    """The number of questions the document does not have. Raises ValueError when it is not the interview as
    sent: a whole section missing, or fewer than half of the questions in it (the workbook says to keep the questions
    and tables as they are). A PDF carries only the question rows back, so only those are counted for one."""
    found = {question.id for _row, question in match_rows(questions, rows) if question is not None}
    checked = [q for q in questions if q.kind == 'question'] if pdf else list(questions)
    if not checked:
        return 0
    missing = [q for q in checked if q.id not in found]
    sections = list(dict.fromkeys(q.section_title for q in checked))
    gone = [s for s in sections if all(q.id not in found for q in checked if q.section_title == s)]
    if gone or len(missing) * 2 > len(checked):
        parts = []
        if gone:
            names = ', '.join(f'"{name}"' for name in gone[:3]) + (f' and {len(gone) - 3} more' if len(gone) > 3 else '')
            parts.append(f'the section{"s" if len(gone) > 1 else ""} {names} {"are" if len(gone) > 1 else "is"} missing')
        parts.append(f'{len(missing)} of {len(checked)} questions are not in it')
        raise ValueError(f"This document doesn't match your interview: {' and '.join(parts)}. Nothing was changed. "
                         'Download the Word file again (it has your saved answers), fill it in without removing '
                         'questions or tables, and upload that copy.')
    return len(missing)


def merge_answers(interview, rows, *, confirm, source, pdf=False):
    """Write the rows' answers into the matching questions; returns (updated, unmatched, missing). Raises
    ValueError when the document is not the interview as sent (check_document); nothing is written then.

    A blank cell never erases an answer already given, a suggestion left unchanged under its SUGGESTED label is not
    taken as accepted, N/A is used only where the question allows it. With `confirm` the answers count as confirmed,
    else they are filled in for confirming. `source` is recorded on every answer it changes."""
    now = timezone.now()
    imported = unmatched = 0
    with transaction.atomic():
        questions = list(interview.questions.select_for_update().filter(kind__in=ANSWERABLE_KINDS)
                         .order_by('section_position', 'position'))
        missing = check_document(questions, rows, pdf=pdf)
        for row, question in match_rows(questions, rows):
            if question is None:
                unmatched += 1
                continue
            if question.kind == 'chart':
                row = as_chart_row(row)  # the "Chart: <type>" line is the broker's; the seller fills the rows
            if row['notApplicable'] and not question.allow_na:
                continue  # N/A is not allowed for this question; keep what is there
            if row['notApplicable']:
                state, answer, reason = Question.AnswerState.NOT_APPLICABLE, question.answer, row['naReason'][:1000] or question.na_reason
            else:
                text = row['answer'].strip()
                if not text and (question.answer or question.answer_state == Question.AnswerState.NOT_APPLICABLE):
                    continue  # a blank cell (e.g. an older download) never erases an answer given on the page
                if tabular(question.kind):
                    text = cell_answer(question, text)
                if row['suggested'] and norm_text(text) == norm_text(question.answer):
                    continue  # still under the SUGGESTED label and unchanged: the seller has not accepted it yet
                answer, reason = text[:MAX_ANSWER] or None, question.na_reason
                unchanged = norm_text(answer or '') == norm_text(question.answer or '')
                if not answer:
                    state = Question.AnswerState.OPEN
                elif confirm or (unchanged and question.answer_state == Question.AnswerState.CONFIRMED):
                    state = Question.AnswerState.CONFIRMED  # an upload never takes back a confirmation
                else:
                    state = Question.AnswerState.PREFILLED
            if (answer or None) == (question.answer or None) and state == question.answer_state \
                    and (reason or None) == (question.na_reason or None):
                continue
            if (answer or None) != (question.answer or None):
                question.prefill_source = source
            question.answer, question.answer_state, question.na_reason = answer or None, state, reason or None
            question.confirmed_at = now if state == Question.AnswerState.CONFIRMED else None
            question.row_version += 1
            question.save()
            imported += 1
        if interview.status == Interview.Status.SENT or imported:
            interview.status = Interview.Status.IN_PROGRESS if interview.status == Interview.Status.SENT else interview.status
            interview.save(update_fields=['status', 'updated_at'])
    return imported, unmatched, missing
