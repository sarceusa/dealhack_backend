"""Parse the client's reference Word files: Listing Info emails and approved listing copy.

The files are confidential and are read at run time from the client folder; nothing here embeds them.
"""
import hashlib
import re
from pathlib import Path

LABELS = {
    'website': re.compile(r'^website title\s*:?\s*(.*)$', re.I),
    'bbs': re.compile(r'^bbs\s*&\s*all other sites title[^:]*:\s*(.*)$', re.I),
    'subtitle': re.compile(r'^bbs subtitle\s*:?\s*(.*)$', re.I),
    'description': re.compile(r'^description\s*:?\s*(.*)$', re.I),
    'representation': re.compile(r'^(this .* is represented by\s*:?)\s*(.*)$', re.I),
}
INLINE = {
    'approved': re.compile(r'^approved\s*:\s*(.*)$', re.I),
    'bbsListing': re.compile(r'^bbs listing\s*:\s*(.*)$', re.I),
    'blast': re.compile(r'^email blast\s*:\s*(.*)$', re.I),
}
STANDARD_RENEWAL = re.compile(r'no auto renew on diamond', re.I)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def paragraphs(path):
    import docx

    document = docx.Document(str(path))
    return [' '.join(p.text.replace('\xa0', ' ').split()) for p in document.paragraphs if p.text.strip()]


def _label_of(line):
    for key, pattern in LABELS.items():
        match = pattern.match(line)
        if match:
            return key, match
    for key, pattern in INLINE.items():
        if pattern.match(line):
            return key, None
    return None, None


def parse_listing_info(path, number):
    """One Listing Info email -> the JSON shape used by import_listing_examples and ListingExamples.jsx."""
    path = Path(path)
    lines = paragraphs(path)
    inline, blocks, current = {}, {}, None
    for line in lines:
        for key, pattern in INLINE.items():
            match = pattern.match(line)
            if match:
                inline[key] = match.group(1).strip()
                current = None
                break
        else:
            key, match = _label_of(line)
            if key:
                current = key
                blocks[key] = []
                if key == 'representation':
                    blocks[key].append(match.group(1).strip())
                    if match.group(2).strip():
                        blocks[key].append(match.group(2).strip())
                elif match.group(1).strip():
                    blocks[key].append(match.group(1).strip())
            elif current:
                blocks[current].append(line)

    def first(key):
        return (blocks.get(key) or [''])[0]

    listing = inline.get('bbsListing', '')
    tier_match = re.match(r'\s*(Showcase|Diamond)', listing, re.I)
    renewal_match = re.search(r'\((.*)\)', listing)
    description = blocks.get('description', [])
    representation = blocks.get('representation', [])
    titles = {'website': first('website'), 'bbs': first('bbs'), 'subtitle': first('subtitle')}
    titles.update({'websiteCharacterCount': len(titles['website']), 'bbsCharacterCount': len(titles['bbs']),
                   'subtitleCharacterCount': len(titles['subtitle'])})
    stem = re.sub(r'^\d+_', '', path.stem)
    row = {
        'referenceId': f'DH-LIST-{number:03d}',
        'exampleNumber': number,
        'emailSubject': stem.replace('_', ' '),
        'sourceFile': path.name,
        'sourceSha256': sha256(path),
        'isRelaunch': 'relaunch' in path.name.lower(),
        'publication': {'approvalRaw': inline.get('approved', '')},
        'bbs': {'tierInstructionRaw': listing, 'tierFromSource': tier_match.group(1).title() if tier_match else '',
                'renewalInstructionRaw': renewal_match.group(1).strip() if renewal_match else ''},
        'blast': {'instructionsRaw': inline.get('blast', '')},
        'titles': titles,
        'descriptionInstructions': {
            'websiteRaw': next((d for d in description if d.lower().startswith('website')), ''),
            'otherSitesRaw': next((d for d in description if d.lower().startswith('all other')), ''),
        },
        'representation': {'introRaw': representation[0] if representation else '',
                           'brokerageRaw': representation[1] if len(representation) > 1 else '',
                           'brokerDescriptionRaw': representation[2] if len(representation) > 2 else ''},
    }
    row['validationFlags'] = listing_flags(row)
    return row


def listing_flags(row):
    flags = []
    titles = row['titles']
    for key, label, limit in (('website', 'Website title', 140), ('bbs', 'BBS title', 70), ('subtitle', 'BBS subtitle', 70)):
        if not titles[key]:
            flags.append({'code': f'{key}_title_missing', 'severity': 'warning', 'detail': f'{label} is missing in the source'})
        elif len(titles[key]) > limit:
            flags.append({'code': f'{key}_title_over_{limit}', 'severity': 'warning',
                          'detail': f'{label} has {len(titles[key])} characters; the current limit is {limit}'})
    blast = row['blast']['instructionsRaw']
    if not re.search(r'\d', blast):
        flags.append({'code': 'blast_date_missing', 'severity': 'info', 'detail': f'No blast date in the source ("{blast}")'})
    elif not re.search(r'\b20\d\d\b', blast):
        flags.append({'code': 'blast_year_unconfirmed', 'severity': 'info', 'detail': 'The blast date has no year'})
    if row['bbs']['tierFromSource'] == 'Diamond' and not STANDARD_RENEWAL.search(row['bbs']['renewalInstructionRaw']):
        flags.append({'code': 'diamond_renewal_variant', 'severity': 'warning',
                      'detail': f"Non-standard Diamond renewal: {row['bbs']['renewalInstructionRaw']}"})
    if not row['bbs']['tierFromSource']:
        flags.append({'code': 'tier_missing', 'severity': 'warning', 'detail': 'No BBS tier in the source'})
    return flags


# ---- approved listing copy ---------------------------------------------------------------------

OVERVIEW_HEADINGS = [
    ('businessModel', re.compile(r'^business model$', re.I)),
    ('sbaFinancing', re.compile(r'^(sba|seller financing|lending opportunities|financing)\b.{0,40}$', re.I)),
    ('digitalMarketing', re.compile(r'^digital marketing\b.{0,40}$', re.I)),
    ('operations', re.compile(r'^operations$', re.I)),
    ('growthOpportunities', re.compile(r'^growth opportunities$', re.I)),
    ('brokerTakeaways', re.compile(r'^(business )?broker takeaways:?$', re.I)),
    ('summary', re.compile(r'^summary$', re.I)),
]
CODE_NAME = re.compile(r'^code name\s*[:;–—-]?\s*(.*)$', re.I)
NAME_RE = re.compile(r'^(?P<deal>.+?) OM (?P<version>.+?) - APPROVED', re.I)


def parse_approved_copy(path):
    path = Path(path)
    lines = paragraphs(path)
    match = NAME_RE.match(path.stem)
    deal_label = match.group('deal') if match else path.stem
    version = match.group('version') if match else ''
    marketplace, overview, code_name = [], {'intro': []}, ''
    part, section = None, 'intro'
    for line in lines:
        lowered = line.lower()
        if lowered == 'marketplace content':
            part = 'marketplace'
            continue
        if lowered == 'company overview' and part == 'marketplace':
            part, section = 'overview', 'intro'
            continue
        code = CODE_NAME.match(line)
        if code:
            code_name = code_name or code.group(1).strip()
            if part == 'overview':
                break  # anything after the overview's code name is not listing copy
            continue
        if lowered.startswith('source status'):
            continue
        if part == 'marketplace':
            marketplace.append(line)
        elif part == 'overview':
            heading = None if line.endswith('.') else next((key for key, pattern in OVERVIEW_HEADINGS if pattern.match(line)), None)
            if heading:
                section = heading
                overview.setdefault(section, [])
                continue
            overview.setdefault(section, []).append(line)
    text = '\n\n'.join(marketplace)
    return {
        'source_file': path.name, 'source_sha256': sha256(path), 'deal_label': deal_label, 'version_label': version,
        'is_relaunch': 'relaunch' in version.lower(), 'marketplace': text, 'marketplace_chars': len(text),
        'overview': {key: '\n\n'.join(value) for key, value in overview.items() if value}, 'code_name': code_name[:120],
    }
