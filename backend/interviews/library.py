"""Historical questionnaire library: parsing the legacy Word files and picking questions per industry.

The legacy files are reference material only. The generator tailors and de-duplicates; it never
treats a legacy file as an approved template.
"""
import re
from pathlib import Path

# Client form industries (legacy_react_client/src/lib/api.js INDUSTRIES) -> legacy library keys, best first.
INDUSTRY_LIBRARY = {
    'E-commerce': ['ecommerce', 'b2b-ecommerce-products', 'ecommerce-wholesale'],
    'Amazon': ['amazon', 'ecommerce-amazon', 'vendor-seller-central'],
    'SaaS': ['saas', 'subscription-based-apps'],
    'Agency': ['marketing-firm', 'website-development-firms', 'online-service-co'],
    'Wholesale': ['ecommerce-wholesale', 'b2b', 'warehouse-operations'],
    'Services': ['online-service-co', 'b-m-service-provider', 'consulting-company'],
    'Manufacturing': ['manufacturing-retail', 'ecommerce-man'],
    'Other': ['online-service-co', 'ecommerce'],
}
GENERAL_KEY = 'general'

# Used when the library has not been imported (and in tests): a small, neutral starting set.
DEFAULT_QUESTIONS = [
    ('General Information', 'List all domains, accounts, platforms and other assets included in the sale.'),
    ('General Information', 'Legal name and address of the entity that owns and operates the business.'),
    ('General Information', 'List all owners / shareholders and their ownership percentages.'),
    ('General Information', 'Why are you selling the business, and what would an ideal transition look like?'),
    ('General Information', 'When was the business founded, and are you the original owner?'),
    ('General Information', 'Describe the products and/or services offered and who buys them.'),
    ('Work Load', 'How many hours per week do you work in the business, and on which tasks?'),
    ('Work Load', 'List employees and contractors with their roles and full/part-time status.'),
    ('Operations', 'Describe daily operations and the main systems and tools used.'),
    ('Operations', 'Who are your key suppliers or partners, and are there written agreements?'),
    ('Marketing & Scale', 'Which marketing channels drive customers today, and what does acquisition cost?'),
    ('Marketing & Scale', 'What growth opportunities would a new owner be best placed to pursue?'),
    ('KPI Data', 'Provide revenue, gross profit and owner earnings for the last two years and trailing twelve months.'),
    ('KPI Data', 'What are your top customers or products, and what share of revenue do they represent?'),
]


def library_key(file_name):
    """'Seller Interview - eCommerce & Amazon.docx' -> 'ecommerce-amazon'."""
    stem = Path(file_name).stem
    stem = re.sub(r'^seller interview\s*-\s*', '', stem, flags=re.I)
    stem = stem.replace('&', ' ').lower()
    return re.sub(r'[^a-z0-9]+', '-', stem).strip('-')


def _is_heading(paragraph, text):
    if paragraph.style is not None and paragraph.style.name.startswith(('Heading', 'Title')):
        return len(text) <= 80 and not text.endswith('?')
    sizes = [run.font.size.pt for run in paragraph.runs if run.text.strip() and run.font.size]
    big = bool(sizes) and max(sizes) >= 16
    return big and len(text) <= 80 and not text.endswith('?')


def _is_bold(paragraph):
    """Every visible run is bold, set on the run or inherited from the paragraph style."""
    runs = [run for run in paragraph.runs if run.text.strip()]
    style_bold = bool(paragraph.style is not None and paragraph.style.font.bold)
    return bool(runs) and all(run.bold or (run.bold is None and style_bold) for run in runs)


def _is_list_item(paragraph):
    numbered = paragraph._p.pPr is not None and paragraph._p.pPr.numPr is not None
    return numbered or (paragraph.style is not None and paragraph.style.name.startswith('List'))


# Some legacy files are completed interviews of past sellers. Their answers must never become questions.
ANSWER_URL_RE = re.compile(r'https?://|\bwww\.|\b[\w-]+\.(?:com|net|org|io|co|ca|uk|shop|store|ai|app)\b|\S+@\S+\.\w+', re.I)


def looks_like_answer(text, previous_prompt=''):
    """True for text that is seller data rather than a question (domains, URLs, a lone name under 'competitors')."""
    text = text.strip()
    if '?' in text and not ANSWER_URL_RE.match(text):
        return False
    if ANSWER_URL_RE.search(text):
        return True
    words = text.rstrip(':').split()
    return (text.endswith(':') and len(words) <= 3 and 'competitor' in previous_prompt.lower()
            and all(w[:1].isupper() for w in words))


def _continues(previous, text):
    """A question broken over two paragraphs: '... life-' + 'time value', '... or {c} any' + 'other outside ...',
    '... (i.e., SEO, PPC management,' + 'Content Development, ... etc.)' (a bracket closed on the next line)."""
    if not previous:
        return False
    if previous.count('(') > previous.count(')') and text.count(')') > text.count('('):
        return True
    return (text[:1].islower() or text[:1] == ')') and (
        previous.endswith((',', '-')) or previous.count('(') > previous.count(')')
        or not previous.endswith(('.', '?', '!', ':')))


def parse_legacy_docx(path, skipped=None):
    """Return [(section_title, prompt), ...] from one legacy questionnaire.

    Questions in most files are bold. Where a file also holds a past seller's answers, those are plain
    paragraphs directly under a bold question: they are dropped (and listed in `skipped` when given).
    Files written entirely in plain text, bulleted or numbered lists keep every line.
    """
    import docx

    document = docx.Document(str(path))
    skipped = skipped if skipped is not None else []
    paragraphs = []
    for paragraph in document.paragraphs:
        text = ' '.join(paragraph.text.split())
        if text and not text.lower().startswith('seller interview'):
            paragraphs.append((paragraph, text))
    has_bold_questions = any(_is_bold(p) and not _is_heading(p, t) for p, t in paragraphs)

    section = 'General Information'
    rows, seen = [], set()
    previous_kind = None  # 'question' (bold), 'answer' (skipped plain text under it) or 'plain'
    last_bold = None  # formatting of the last kept prompt; a continuation must match it
    for paragraph, text in paragraphs:
        if _is_heading(paragraph, text):
            section = text.title() if text.isupper() else text
            previous_kind = None
            continue
        if paragraph.alignment == 1 and not rows:  # centered subtitle such as "SaaS and Similar Models"
            continue
        bold = _is_bold(paragraph)
        previous_prompt = rows[-1][1] if rows else ''
        if (rows and rows[-1][0] == section and bold == last_bold and not looks_like_answer(text)
                and _continues(previous_prompt, text)):
            joiner = '' if previous_prompt.endswith('-') else ' '
            rows[-1] = (section, previous_prompt + joiner + text)
            seen.add(rows[-1][1].lower())
            continue
        if (has_bold_questions and not bold and previous_kind in ('question', 'answer')
                and not _is_list_item(paragraph) and '?' not in text and not text.endswith(':')):
            skipped.append(text)
            previous_kind = 'answer'
            continue
        if looks_like_answer(text, previous_prompt):
            skipped.append(text)
            continue
        previous_kind = 'question' if bold else 'plain'
        last_bold = bold
        if len(text) < 8 or text.lower() in seen:
            continue
        seen.add(text.lower())
        rows.append((section, text))
    return rows


def normalize_prompt(text):
    return re.sub(r'[^a-z0-9 ]', '', text.lower()).strip()
