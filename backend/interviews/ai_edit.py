"""The AI editing box of the broker's interview editor (Track A5).

The broker types an instruction; the AI proposes changes to the interview's outline:
  add     {after: row or null, section, kind: question | note | table, text, columns (tables)}
  update  {id, text}                      the question's wording
  remove  {id}
  move    {id, after: row or null, section}  a row moves into the section of the row it follows
  rename_section {from, to}
The AI sees the outline only: short row ids (r1, r2, … in document order), sections, kinds, question texts and whether
each row is answered. Never an answer. Each change is checked here (its rows exist, the kind can be added, it has text,
it is inside the chosen section, at most MAX_REMOVALS removals) and a change that cannot be used is left out with the
reason, so the rest of the proposal still reaches the broker. The proposal goes back with real ids for the editor's
preview; nothing is saved here. The broker applies what they keep and the editor's autosave saves it, through the same
path as a manual edit. A removal or move of an answered row is flagged (`answered`): the editor asks the broker to tick
a removal of one before it is applied.
"""
import json

from operations.ai import ai_complete, extract_json

KIND = 'interview_edit'
MAX_INSTRUCTION = 1000
MAX_TEXT = 1000
MAX_SECTION = 200
MAX_OPERATIONS = 60
MAX_REMOVALS = 20
OUTLINE_BUDGET = 16000  # characters of question text sent (about 4K tokens): a long interview sends shorter texts
ADDABLE = ('question', 'note', 'table')
TABLE_COLUMNS = ['Item', 'Details']  # a new table without columns gets these, so the seller has rows to fill
OPERATIONS = ('add', 'update', 'remove', 'move', 'rename_section')

SYSTEM = (
    'You edit the outline of a Seller Interview: the questionnaire a business broker sends the owner of a company that '
    'is for sale. You get the broker\'s instruction and the interview\'s sections and rows (id, kind, text, whether the '
    'owner already answered it). Reply with the changes that carry out the instruction, and nothing else. Rules:\n'
    '- Row kinds: "question" (the owner answers it), "note" (guidance, nothing to answer), "table" (the owner fills '
    'rows under "columns"), "chart" and "image" (cannot be added).\n'
    '- Changes, applied in the order you list them:\n'
    '  {"op": "add", "after": "<row id, or null for the start of the section>", "section": "<section name>", '
    '"kind": "question", "text": "..."} (a table also has "columns": ["...", "..."]);\n'
    '  {"op": "update", "id": "r3", "text": "<new wording>"};\n'
    '  {"op": "remove", "id": "r7"};\n'
    '  {"op": "move", "id": "r2", "after": "<row id>"} or {"op": "move", "id": "r2", "after": null, "section": "<name>"};\n'
    '  {"op": "rename_section", "from": "<name>", "to": "<new name>"}.\n'
    '- Put each new question in the section its topic belongs to (at its end), unless the instruction says where. '
    'Several rows added after the same row keep the order you list them in. A new section is made by adding rows with '
    'a new section name.\n'
    '- Questions are short, plain and addressed to the owner ("you"), one topic per question, in the style of the '
    'existing rows. Do not repeat a question the interview already asks.\n'
    '- Never write answers. Change, move or remove only rows the instruction concerns; remove only when asked to.\n'
    '- When "focusSection" is given, change only that section.\n'
    'Return ONLY JSON: {"summary": "<one sentence on what you changed>", "operations": [...]}.'
)


def answered(question):
    return bool((question.answer or '').strip()) or question.answer_state in ('confirmed', 'not_applicable')


def _short(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def outline(interview):
    """(sections for the AI: [{name, rows: [{id, kind, text, answered}]}], {short id: Question})."""
    questions = list(interview.questions.all())
    limit = max(60, min(300, OUTLINE_BUDGET // max(1, len(questions))))
    sections, ids = {}, {}
    for number, question in enumerate(questions, start=1):
        short = f'r{number}'
        ids[short] = question
        sections.setdefault(question.section_title, []).append(
            {'id': short, 'kind': question.kind or 'question', 'text': _short(question.prompt, limit),
             'answered': answered(question)})
    return [{'name': name, 'rows': rows} for name, rows in sections.items()], ids


def request_text(instruction, focus, sections):
    payload = {'instruction': instruction, **({'focusSection': focus} if focus else {}), 'sections': sections}
    return 'Change the interview outline as the instruction says.\n' + json.dumps(payload, ensure_ascii=False)


def parse(text):
    """{'summary', 'operations'} from the AI's reply; raises ValueError when it is not the expected JSON."""
    data = extract_json(text)
    if not isinstance(data, dict) or not isinstance(data.get('operations'), list):
        raise ValueError('expected {"summary": "...", "operations": [...]}')
    return {'summary': _short(data.get('summary') or '', 300), 'operations': data['operations']}


def reply_problem(text):
    try:
        parse(text)
    except ValueError as exc:
        return str(exc)
    return None


def _text(value, limit):
    return ' '.join(str(value or '').split())[:limit] if isinstance(value, (str, int, float)) else ''


class _Checker:
    """Checks the AI's changes one by one; keeps the usable ones (with real ids) and the reasons for the others."""

    def __init__(self, ids, focus):
        self.ids, self.focus = ids, focus
        self.sections = {q.section_title for q in ids.values()}
        self.kept, self.dropped, self.touched, self.over = [], [], set(), 0
        self.removals = 0

    def drop(self, reason):
        self.dropped.append(reason)

    def row(self, op, key='id'):
        value = op.get(key)
        return self.ids.get(str(value)) if value not in (None, '') else None

    def outside(self, section):
        return self.focus is not None and section != self.focus

    def outside_note(self):
        return f'A change outside the section “{self.focus}” was left out.'

    def check(self, op):
        if not isinstance(op, dict):
            return self.drop('A change the editor cannot read was left out.')
        name = str(op.get('op') or '')
        if name not in OPERATIONS:
            return self.drop(f'An unknown change (“{_text(name, 40) or "none"}”) was left out.')
        getattr(self, name)(op)

    def _changed(self, question, op):
        if question is None:
            self.drop('A change to a row that is not in the interview was left out.')
            return False
        if self.outside(question.section_title):
            self.drop(self.outside_note())
            return False
        if question.id in self.touched:
            self.drop(f'A second change to the same row (“{_short(question.prompt, 60)}”) was left out.')
            return False
        return True

    def add(self, op):
        kind = op.get('kind') or 'question'
        if kind not in ADDABLE:
            return self.drop(f'A new {_text(kind, 20)} block was left out: the AI can add questions, notes and tables.')
        text = _text(op.get('text'), MAX_TEXT)
        if not text:
            return self.drop('A new row with no text was left out.')
        anchor = self.row(op, 'after')
        if op.get('after') not in (None, '') and anchor is None:
            return self.drop('A new row after a row that is not in the interview was left out.')
        section = _text(op.get('section'), MAX_SECTION) or (anchor.section_title if anchor else self.focus)
        if not section:
            return self.drop('A new row with no section was left out.')
        if self.outside(section):
            return self.drop(self.outside_note())
        if anchor is not None and anchor.section_title != section and section in self.sections:
            anchor = None  # into an existing section: at its start, not after a row of another section
        # (a new section starts right after its anchor)
        change = {'op': 'add', 'after': str(anchor.id) if anchor else None, 'section': section, 'kind': kind, 'text': text}
        if kind == 'table':
            raw = op['columns'] if isinstance(op.get('columns'), list) else []
            columns = [c for c in (_text(c, 60) for c in raw) if c]
            change['columns'] = columns[:8] or list(TABLE_COLUMNS)
        self.kept.append(change)

    def update(self, op):
        question = self.row(op)
        if not self._changed(question, op):
            return
        text = _text(op.get('text'), MAX_TEXT)
        if not text:
            return self.drop('A change with no text was left out.')
        if text == ' '.join(question.prompt.split()):
            return self.drop(f'A change that leaves “{_short(text, 60)}” as it is was left out.')
        self.touched.add(question.id)
        self.kept.append({'op': 'update', 'id': str(question.id), 'text': text, 'answered': answered(question)})

    def remove(self, op):
        question = self.row(op)
        if not self._changed(question, op):
            return
        if self.removals >= MAX_REMOVALS:
            self.over += 1
            return
        self.removals += 1
        self.touched.add(question.id)
        self.kept.append({'op': 'remove', 'id': str(question.id), 'answered': answered(question)})

    def move(self, op):
        question = self.row(op)
        if not self._changed(question, op):
            return
        anchor = self.row(op, 'after')
        if op.get('after') not in (None, '') and anchor is None:
            return self.drop('A move after a row that is not in the interview was left out.')
        if anchor is not None and anchor.id == question.id:
            return self.drop('A move of a row after itself was left out.')
        section = anchor.section_title if anchor else _text(op.get('section'), MAX_SECTION)
        if not section:
            return self.drop('A move with no place to go was left out.')
        if self.outside(section):
            return self.drop(self.outside_note())
        self.touched.add(question.id)
        self.kept.append({'op': 'move', 'id': str(question.id), 'after': str(anchor.id) if anchor else None,
                          'section': section, 'answered': answered(question)})

    def rename_section(self, op):
        old, new = _text(op.get('from'), MAX_SECTION), _text(op.get('to'), MAX_SECTION)
        if old not in self.sections:
            return self.drop('A renamed section that is not in the interview was left out.')
        if self.outside(old):
            return self.drop(self.outside_note())
        if not new or new == old:
            return self.drop(f'A rename of “{old}” with no new name was left out.')
        self.kept.append({'op': 'rename_section', 'from': old, 'to': new})

    def result(self, operations):
        for op in operations[:MAX_OPERATIONS]:
            self.check(op)
        if len(operations) > MAX_OPERATIONS:
            self.drop(f'{len(operations) - MAX_OPERATIONS} more changes were left out: at most {MAX_OPERATIONS} at a time.')
        if self.over:
            self.drop(f'{self.over} more removal{"s" if self.over != 1 else ""} were left out: at most {MAX_REMOVALS} '
                      'at a time.')
        return self.kept, self.dropped


def check(operations, ids, focus=None):
    """(usable changes with real ids, reasons for the ones left out)."""
    return _Checker(ids, focus).result(operations)


def propose(interview, instruction, focus=None):
    """The AI's proposal for the instruction: {summary, operations, dropped}. Raises AiRejected / AiBlocked."""
    sections, ids = outline(interview)
    text = ai_complete(KIND, request_text(instruction, focus, sections), system=SYSTEM, deal=interview.deal,
                       agent='interview-editor', validate=reply_problem)
    reply = parse(text)
    operations, dropped = check(reply['operations'], ids, focus)
    return {'summary': reply['summary'], 'operations': operations, 'dropped': dropped}
