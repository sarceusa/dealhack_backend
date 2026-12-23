"""The CIM's internal source manifest (D88): every statement and figure of a version with the evidence behind it, for the
broker and the owner. It is never part of the document a buyer reads.

One row per element (a card, a figure tile, a table row, a chart value, a paragraph, a financial figure, a picture): the
page and element, the claim, its source (the seller's answer, a verified research finding with its address and date, the
approved financial review, the deal record, a picture's licence), the supporting passage, whether it is verified, and how
sure the match is. The match is made by code: the figures of the claim must be in the passage, then the words decide; a
claim nothing supports says so and is listed in the quality report."""
import csv
import io
import json
import re

from .facts import UNVERIFIED_RE
from .writer import _normalize, _numbers, unsupported

COLUMNS = ('page', 'pageTitle', 'element', 'claim', 'sourceType', 'source', 'passage', 'date', 'status', 'confidence')
WORD = re.compile(r'[a-z][a-z-]{3,}')
STOP = set('that this with from have which their there about into more than other they were been also each when where will '
           'would could company business through over under between while such only some many most page'.split())
STEM = 5
VERIFIED, CONFIRMED, ESTIMATE, UNSUPPORTED = 'verified', 'confirmed by the seller', "management's estimate", 'no source found'


def _stems(text):
    return {w[:STEM] for w in WORD.findall(str(text or '').lower()) if w not in STOP}


def _match(claim, sources):
    """(source, share of the claim's words found, its figures are all there) of the best source for a claim."""
    words, best = _stems(claim), (None, 0.0, False)
    figures = bool(_numbers(_normalize(claim)))
    for source in sources:
        shared = len(words & source['stems']) / max(1, len(words))
        exact = figures and not unsupported(claim, source['text'])
        if (exact, shared) > (best[2], best[1]):
            best = (source, shared, exact)
    return best


def elements_of(page):
    """[(element, claim)] of a page's statements."""
    from .modules import _chart_display, from_text

    m = from_text(page.get('body') or '')
    found = [('takeaway line', page['lede'])] if page.get('lede') else []
    found += [('headline', page['headline'])] if page.get('headline') else []
    found += [(f'paragraph {n}', p) for n, p in enumerate(m['paragraphs'], start=1)]
    found += [(f'card {n}', f"{c['title']}: {c['text']}") for n, c in enumerate(m['cards'], start=1)]
    found += [(f'figure {n}', ' '.join(p for p in (s['value'], s['label'], s['note']) if p)) for n, s in enumerate(m['stats'], start=1)]
    found += [(f'step {n}', f"{s['title']}: {s['text']}") for n, s in enumerate(m['steps'], start=1)]
    found += [(f'milestone {n}', f"{s['title']}: {s['text']}") for n, s in enumerate(m['timeline'], start=1)]
    if m['table']:
        found += [(f'table row {n}', '; '.join(c for c in row if c)) for n, row in enumerate(m['table']['rows'], start=1)]
    if m['chart']:
        found += [(f'chart value {n}', f"{i['label']}: {_chart_display(i['value'], m['chart']['unit'])}")
                  for n, i in enumerate(m['chart']['items'], start=1)]
    if m['takeaway']:
        found.append(('key insight', m['takeaway']['text']))
    return found


def _sources(deal):
    """Everything a claim may rest on: [{type, label, text, passage, date, status, confidence, stems}]."""
    from .financial_pages import approved_review
    from .outline import _buyer_answers
    from .writer import _company, key_figures

    found = []

    def add(kind, label, text, date='', status=VERIFIED, confidence='high'):
        found.append({'type': kind, 'label': label, 'text': text, 'passage': ' '.join(str(text).split())[:400], 'date': date,
                      'status': status, 'confidence': confidence, 'stems': _stems(text)})

    review = approved_review(deal)
    if review is not None:
        dated = review.approved_at.date().isoformat()
        for figure in key_figures(deal):
            add('financial review', f'Approved financial review, version {review.version}', figure, dated)
    interview = deal.interviews.order_by('-created_at').first()
    for q in _buyer_answers(interview):
        estimate = bool(UNVERIFIED_RE.search(q.answer or ''))
        add('seller interview', f'{q.section_title}: {q.prompt}'[:200], f'{q.prompt} {q.answer}',
            q.updated_at.date().isoformat() if getattr(q, 'updated_at', None) else '',
            ESTIMATE if estimate else CONFIRMED, 'medium' if estimate else 'high')
        found[-1]['passage'] = ' '.join((q.answer or '').split())[:400]
    for item in deal.research_items.filter(verified_at__isnull=False).order_by('created_at'):
        add('research', item.source_url or 'Research finding', item.statement,
            item.retrieved_at.date().isoformat() if item.retrieved_at else '', VERIFIED, item.confidence or 'medium')
        if item.quote:
            found[-1]['passage'] = ' '.join(item.quote.split())[:400]
    for name, value in _company(deal).items():
        if value:
            add('deal record', f'Deal record: {name}', str(value))
    return found


def _with_exhibits(rows, deal, cim):
    """The rows with one for each figure of the pages' exhibits, matched like any other claim; what code worked out says so."""
    from .datasets import CALCULATED

    sources, out = _sources(deal), list(rows)
    for number, page in enumerate(cim.pages, start=1):
        for block in page.get('blocks') or []:
            if block.get('type') != 'exhibit':
                continue
            data = block.get('data') or {}
            entries = data.get('rows') or data.get('items') or [{k: v for k, v in data.items() if isinstance(v, (int, float))}]
            for n, entry in enumerate(entries, start=1):
                name = str(entry.get('name') or entry.get('label') or entry.get('place') or block.get('title') or '')
                stated = {k: v for k, v in entry.items() if isinstance(v, (int, float)) and k not in CALCULATED}
                claim = f"{name}: " + ', '.join(f'{v:g}' if isinstance(v, float) else f'{v:,}' for v in stated.values())
                best = max(sources, key=lambda s: (sum(1 for v in stated.values() if _shows(v, s['text'])), len(_stems(name) & s['stems'])), default=None)
                exact = best is not None and stated and all(_shows(v, best['text']) for v in stated.values())
                calculated = [k for k in entry if k in CALCULATED]
                out.append({'page': number, 'pageTitle': page.get('title') or '', 'element': f"exhibit: {block.get('title') or block['role']}, row {n}", 'claim': claim[:400],
                            'sourceType': best['type'] if exact else '', 'source': best['label'] if exact else '',
                            'passage': (best['passage'] if exact else block.get('note', '')) + (' Worked out by code: ' + ', '.join(calculated) + '.' if calculated else ''),
                            'date': best['date'] if exact else '', 'status': best['status'] if exact else UNSUPPORTED, 'confidence': best['confidence'] if exact else 'low'})
    return out


def _shows(value, text):
    """Whether a source gives a figure (days may be given in weeks or months, or as turns)."""
    plain = {f'{value:g}', f'{value:,}', f'{value:,.0f}' if float(value) == int(value) else f'{value:,.1f}'}
    if float(value) == int(value):
        plain |= {f'{value // d:g}' for d in (7, 30) if value and value % d == 0}
    bare = re.sub(r'(?<=\d),(?=\d{3})', '', text)
    return not value or any(re.search(rf'(?<![\d.]){re.escape(p)}(?!\d|\.\d)', t) for p in plain for t in (text, bare))


def build(deal, cim):
    """[row] of the version's manifest, in page order."""
    from .financial_pages import KEYS as FINANCIAL_KEYS, approved_review
    from .images import placed

    sources, rows = _sources(deal), []
    review = approved_review(deal)
    whole = {'text': '\n'.join(s['text'] for s in sources)}
    for number, page in enumerate(cim.pages, start=1):
        base = {'page': number, 'pageTitle': page.get('title') or ''}
        if page.get('key') in FINANCIAL_KEYS:
            files = sorted({line.source_file.original_name for line in review.lines.select_related('source_file')
                            if line.source_file_id}) if review else []
            for block in page.get('blocks') or []:
                kind = {'kpis': 'key figures', 'table': 'table', 'chart': 'chart'}.get(block['type'], block['type'])
                claim = block.get('title') or ', '.join(i['label'] for i in block.get('items') or []) or \
                    ', '.join(r[0] for r in block.get('rows') or [])
                rows.append({**base, 'element': kind, 'claim': claim[:400], 'sourceType': 'financial review',
                             'source': f'Approved financial review, version {review.version}' if review else '',
                             'passage': f'Calculated by code from {", ".join(files) or "the figures the broker entered and verified"}.',
                             'date': review.approved_at.date().isoformat() if review and review.approved_at else '',
                             'status': VERIFIED if review else UNSUPPORTED, 'confidence': 'high' if review else 'low'})
            continue
        if page.get('section') == 'Appendix':
            answers = sum(len(b.get('items') or []) for b in page.get('blocks') or [])
            rows.append({**base, 'element': 'answers', 'claim': f'{answers} answers as submitted', 'sourceType': 'seller interview',
                         'source': page.get('title') or '', 'passage': 'The seller\'s own answers, unchanged.', 'date': '',
                         'status': CONFIRMED, 'confidence': 'high'})
            continue
        cited = set(page.get('research_item_ids') or [])
        for element, claim in elements_of(page):
            source, shared, exact = _match(claim, sources)
            has_figures = bool(_numbers(_normalize(claim)))
            grounded = source is not None and (exact or (not has_figures and shared >= 0.34) or (
                has_figures and not unsupported(claim, whole['text']) and shared >= 0.25))
            row = {**base, 'element': element, 'claim': claim[:400]}
            if grounded:
                sure = 'high' if exact and shared >= 0.4 or shared >= 0.6 else 'medium'
                row.update(sourceType=source['type'], source=source['label'], passage=source['passage'], date=source['date'],
                           status=source['status'], confidence=source['confidence'] if sure == 'high' else 'medium')
            else:
                row.update(sourceType='', source='', passage=source['passage'] if source else '', date='',
                           status=UNSUPPORTED if not (cited and shared >= 0.2) else VERIFIED, confidence='low')
            rows.append(row)
    rows = _with_exhibits(rows, deal, cim)
    pictures = placed(deal, cim.pages)
    for number, stored in ([(0, pictures['cover'])] if pictures['cover'] else []) + sorted(pictures['pages'].items()):
        rows.append({'page': number, 'pageTitle': 'Cover' if not number else cim.pages[number - 1].get('title') or '',
                     'element': 'picture', 'claim': stored.original_name or 'picture', 'sourceType': 'picture',
                     'source': {'unsplash': 'Unsplash', 'generated': 'AI-generated image', 'company_supplied': 'Supplied by the company',
                                'licensed': 'Licensed'}.get(stored.source_platform or '', stored.source_platform or 'Not stated'),
                     'passage': ' '.join(p for p in (stored.license_name or '', stored.license_url or '') if p)[:400],
                     'date': stored.created_at.date().isoformat(), 'status': VERIFIED if stored.source_platform else UNSUPPORTED,
                     'confidence': 'high' if stored.source_platform else 'low'})
    return rows


def to_csv(rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, extrasaction='ignore')
    writer.writeheader()
    for row in rows:  # a cell that starts like a formula is kept as text in a spreadsheet
        writer.writerow({k: ("'" + str(v) if str(v)[:1] in ('=', '+', '-', '@') else v) for k, v in row.items()})
    return ('\ufeff' + buffer.getvalue()).encode()


def to_json(rows):
    return json.dumps(rows, ensure_ascii=False, indent=1).encode()


def summary(rows):
    """{status: count} plus the claims nothing supports."""
    counts = {}
    for row in rows:
        counts[row['status']] = counts.get(row['status'], 0) + 1
    return {'counts': counts, 'unsupported': [r for r in rows if r['status'] == UNSUPPORTED]}
