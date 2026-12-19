"""The deal material the interview AI may read, as labelled blocks the model cites as its sources.

Included: company name, industry and website, the business description, the broker's notes, the first-call
summary, notes and transcript, and the facts research found on the company's own website (deals.auto_research, each
with the page's words). Never included: the asking price and earnings, the seller's name, email and phone, uploaded
documents and the meeting link. Each block is trimmed so one AI call stays small (about 3K tokens).
"""
from deals.auto_research import company_facts
from deals.models import StoredFile

LABELS = {
    'intake': 'intake details',
    'description': 'business description',
    'broker_notes': 'broker notes',
    'first_call': 'first-call notes',
    'research': 'company website',
    'voice_notes': 'broker voice notes',
}
LIMITS = {'description': 3000, 'broker_notes': 1000, 'first_call': 4000, 'research': 2500, 'voice_notes': 2500}
# Stored first-call parts (api.serializers.FIRST_CALL_PARTS), most condensed first so trimming keeps the best.
FIRST_CALL_PARTS = ('First-call summary', 'First-call notes', 'First-call transcript')


def clean(text):
    """Text without blank lines or runs of spaces (line breaks kept: transcripts have speaker turns)."""
    lines = (' '.join(line.split()) for line in (text or '').splitlines())
    return '\n'.join(line for line in lines if line)


def trim(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(' ', 1)[0]
    return cut + ' …'


def voice_notes_text(deal):
    from operations.voice import notes_text

    return notes_text(deal)


def first_call_text(deal):
    rows = (StoredFile.objects.filter(deal=deal, category='first_call', storage_key__isnull=True,
                                      deleted_at__isnull=True, original_name__in=FIRST_CALL_PARTS)
            .exclude(text_content__isnull=True).order_by('-created_at'))
    latest = {}
    for row in rows:
        latest.setdefault(row.original_name, clean(row.text_content))
    parts = [f'{name}: {latest[name]}' for name in FIRST_CALL_PARTS if latest.get(name)]
    # Fathom calls filed to the deal (deals.fathom.file_to), newest first (review I5)
    calls = (StoredFile.objects.filter(deal=deal, category='first_call', source_platform='fathom', deleted_at__isnull=True)
             .exclude(text_content__isnull=True).order_by('-created_at')[:5])
    parts += [clean(row.text_content) for row in calls]
    return '\n'.join(parts)


def deal_material(deal):
    """{key: text} in a fixed order; empty blocks are left out."""
    intake = [f'Company: {deal.company_name}', f'Industry: {deal.industry}']
    if deal.website:
        intake.append(f'Website: {deal.website}')
    material = {'intake': '\n'.join(intake)}
    for key, value in (('description', deal.description), ('broker_notes', deal.broker_notes),
                       ('first_call', first_call_text(deal)), ('research', company_facts(deal)),
                       ('voice_notes', voice_notes_text(deal))):
        value = clean(value)
        if value:
            material[key] = trim(value, LIMITS[key])
    return material


def render_material(material):
    return '\n\n'.join(f'[{key}]\n{text}' for key, text in material.items())


def source_label(value, material):
    """'AI draft from: business description, first-call notes' from the model's source keys (a string or list).
    Keys the material does not hold are ignored."""
    raw = value if isinstance(value, list) else str(value or '').replace('+', ',').replace(' and ', ',').split(',')
    keys = []
    for item in raw:
        key = str(item).strip().strip('[]').lower().replace('-', '_').replace(' ', '_')
        if key in material and key not in keys:
            keys.append(key)
    return 'AI draft from: ' + (', '.join(LABELS[k] for k in keys) if keys else 'the deal intake')
