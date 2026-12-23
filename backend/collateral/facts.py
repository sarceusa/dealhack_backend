"""The seller's answers as facts for the CIM's writer and reviewer (D88).

Both read the same facts, cleaned the same way: an importer's label ("DEMO DATA | ...") goes, and so do the caveat sentences
of a labelled or illustrative answer ("Actual cohorts require order data."), which are notes to the broker and read like a
buyer's diligence list in a CIM. A fact that rests on an estimate keeps "status": "unverified", so the text attributes it to
management and an exhibit is noted as seller-stated. An answer with nothing left (a note about the document itself) is no fact."""
import re

MAX_CHARS = 700
UNVERIFIED_RE = re.compile(r'\b(?:illustrative|estimat\w+|unverified|not verified|modell?ed|assum\w+|demo data|'
                           r'test (?:scenario|assumption)|not (?:actual|publicly) \w+|synthetic)\b', re.I)
LABEL = re.compile(r'^([A-Z][A-Z0-9 &/-]{2,40})\s*\|\s*')
DEMO_LABEL = re.compile(r'^\s*[A-Z0-9 &/-]*\b(?:DEMO|SYNTHETIC|FICTIONAL|SIMULATED)\b[A-Z0-9 &/-]*\|')
DEMO = re.compile(r'\b(?:illustrative|fictional|synthetic|simulated|demo data)\b', re.I)
SENTENCE = re.compile(r'(?<=[.;!?])\s+')
CAVEAT = re.compile(
    r'\b(?:fictional|synthetic|simulated|fixture|for testing|test (?:model|fixture|assumption|scenario|case)'
    r'|not (?:a |an |actual |audited|company|public|publicly|been |seller|balance|yet )\S*'
    r'|unverified|unconfirmed|not (?:verified|confirmed|published|disclosed|available|provided|known)'
    r'|(?:is|are|remain|remains) (?:unavailable|unknown|unverified|not \w+)|no (?:actual|real|independent|claim)\b'
    r'|(?:must|should|needs? to|need) (?:be )?(?:verif|confirm|reconcil|suppl|inspect|captur|collect|check|updat)\w*'
    r'|(?:needs?|requires?|require) (?:\w+ ){0,4}(?:verification|confirmation|diligence|review|evidence|data|register|records?|exports?|'
    r'inventory|counsel|metrics|reconcil\w+)|(?:verify|confirm|request|capture) (?:the |individual |lead |catalog |actual )?\w+'
    r'|subject to (?:verification|counsel|review|confirmation|supplier)\S*|would require|actual \w+ (?:must|need|require|is|are|may|settlement)'
    r'|(?:figures|values|percentages|rankings) are\b|scenario modeling|valuation premium|attribution model|test strategy'
    r'|(?:real|definitive) transaction|counsel and|validate through|source-of-truth|only if consistently)',
    re.I)
DEMO_WORDS = re.compile(r'\b(?:illustrative|fictional|synthetic|simulated|hypothetical|assumed|indicative|sample|modell?ed)\s+', re.I)
ASSUME = re.compile(r'^(?:for (?:this|the)[^,]{0,60}(?:test|scenario|transaction|sale)[^,]{0,20},\s*|for testing,\s*)?(?:assume\s+)?', re.I)


def fact(question, answer, limit=MAX_CHARS):
    """{'question', 'answer', 'status'?} of an answer, or None when nothing a buyer could read is left."""
    question, text = ' '.join(str(question or '').split()), ' '.join(str(answer or '').split())
    label = LABEL.match(text)
    unverified = bool(UNVERIFIED_RE.search(text) or label and 'DEMO' in label.group(1))
    if label:
        text = text[label.end():]
    if label or DEMO.search(text):
        kept = []
        for sentence in SENTENCE.split(text):
            sentence = re.sub(r',? consistent with the sample[^.;]*', '', sentence)
            plain = ASSUME.sub('', DEMO_WORDS.sub('', re.sub(r'\s*\([^)]*\b(?:fictional|test|synthetic)\b[^)]*\)', '', sentence))).strip()
            plain = re.sub(r'\bwould include\b', 'includes', plain)
            if plain and not CAVEAT.search(plain):
                kept.append(plain[:1].upper() + plain[1:])
        text = ' '.join(kept)
        text = re.sub(r';$', '.', re.sub(r'\s+([.,;])', r'\1', text).strip())
    if not text:
        return None
    found = {'question': question, 'answer': text[:limit]}
    return {**found, 'status': 'unverified'} if unverified else found


def without_label(answer):
    """An answer as the seller wrote it, without the importer's label in front."""
    return LABEL.sub('', answer.strip())


def demo_labelled(answers):
    """How many of the answers (texts) an importer labelled as demonstration data."""
    return sum(bool(DEMO_LABEL.match(a or '')) for a in answers)


def facts_of(answers, limit=MAX_CHARS):
    """The facts of [{'question', 'answer'}], the empty ones left out."""
    return [f for f in (fact(a.get('question'), a.get('answer'), limit) for a in answers) if f]
