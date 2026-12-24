"""The slides of a CIM in renderer j1 (D90): the cover, the Important Notice, the contents, each page's slides (chosen by
collateral.planner), the brokerage's page and the appendix. The slide builder (pptx_builder.build_pptx) draws what this returns,
and the page checks read the same plan."""
import re
from datetime import date

from . import compositions as comp
from . import measure, planner
from .datasets import record_of
from .drawing import picture_box, picture_dpi
from .modules import readable

SYNTHETIC = 'Synthetic demonstration — not an authorised offering'
SYNTHETIC_FIGURES = 'Synthetic demonstration, figures included — not an authorised offering'
APPENDIX = 'Appendix'
MIN_DPI = 110  # below this a picture looks soft on a slide and in print
OWN_FIGURES = 'Operating figures: management, unaudited'  # said once at the foot of a page that uses them, not in its text
FACT_LABELS = (('founded', 'Founded'), ('headquarter', 'Base'), ('location', 'Base'), ('employee', 'Team'), ('team', 'Team'), ('reason', 'Transaction'), ('transaction', 'Transaction'))


def _picture(name, item):
    return {'name': name, **{k: item[k] for k in ('size', 'alpha', 'caption') if k in item}}


def _pictures(pictures):
    """({page: [picture]}, {name: bytes}) of the prepared pictures (collateral.images.pictures_of)."""
    data, pages = {}, {}
    pictures = pictures or {}
    for name in ('cover', 'logo'):
        if pictures.get(name):
            data[name] = pictures[name]['data']
    for number, items in (pictures.get('pages') or {}).items():
        for index, item in enumerate(items, start=1):
            name = f'page-{number}-{index}'
            data[name] = item['data']
            pages.setdefault(number, []).append(_picture(name, item))
    return pages, data


def _shape(picture):
    """How a cover picture stands: cut out, wide or tall."""
    width, height = picture['size']
    return 'cut' if picture.get('alpha') else 'wide' if width / height > 1.15 else 'tall'


def context_for(deal, pages, pictures, brand):
    """What the planner knows of the whole deck."""
    record = record_of(pages)
    exhibits = {}
    for page in pages:
        for block in page.get('blocks') or []:
            if block.get('type') == 'exhibit':
                exhibits.setdefault(block['role'], block)
    texts = {n: readable(p.get('body') or '') for n, p in enumerate(pages, start=1) if p.get('section') != APPENDIX}
    return {'company': deal.company_name, 'record': record, 'currency': (record or {}).get('currency', 'USD'), 'exhibits': exhibits, 'pictures': _pictures(pictures)[0], 'texts': texts,
            'facts': facts_for(deal, pages), 'logo': 'logo' if (pictures or {}).get('logo') else None, 'sources': (brand or {}).get('sourceNotes', 'footer') != 'none', 'previous': None, 'side': 'right', 'used': set()}


def facts_for(deal, pages):
    """Up to four facts for the opening page: the snapshot's own rows that are not results, then what the intake knows, then
    the broker's own changes made by a revision request (the page's fact_edits: a new value, or "" to hide the fact; D107)."""
    opening = [p for p in pages if p.get('key') == 'executive-summary']
    rows = [list(r) for p in opening for r in p.get('snapshot') or []]
    edits = {label: value for p in opening for label, value in (p.get('fact_edits') or {}).items()}
    from deals.website import without_tracking

    def first(label):
        return label.lower().split()[0] if label.strip() else ''

    found = [(label, value) for label, value in rows if not re.search(r'revenue|sde|ebitda|margin|profit', label, re.I)]
    known = {first(label) for label, _v in found} | {first(label) for label in edits}  # "Business type" already says the business (D103)
    for label, value in (('Business', getattr(deal, 'industry', '')), ('Website', getattr(deal, 'website', '')), ('Seller', '')):
        if value and str(value).strip().lower() != 'other' and label.lower() not in known:
            found.append((label, without_tracking(str(value)) if label == 'Website' else str(value).strip()))
    for label, value in edits.items():
        at = next((i for i, (old, _v) in enumerate(found) if first(old) == first(label)), None)
        if at is not None:
            found[at] = (found[at][0], value)
        elif value:
            found.append((label, value))
    return [(label, value) for label, value in found if value and len(value) <= 44][:4]


def _cover(deal, brand, pages, ctx, pictures, theme):
    opening = next((p for p in pages if p.get('key') == 'executive-summary'), {})
    line = (opening.get('lede') or opening.get('headline') or '').strip()
    line = '' if line.lower() == deal.company_name.lower() else line
    record, figures = ctx['record'], []
    if record:
        content = planner.record_content(ctx, '')
        latest = planner.short_period(record['periods'][-1])
        figures.append((planner.money(record['revenue'][-1], record['currency'], compact=True), 'Revenue', latest))
        earned = next(((record[k][-1], record[f'{k}Label']) for k in ('sde', 'ebitda') if record[k][-1] is not None), None)
        if earned:
            figures.append((planner.money(earned[0], record['currency'], compact=True), earned[1], latest))
        if content.get('marker'):
            figures.append((content['marker'][2], 'Revenue growth', planner.short_period(record['periods'][content['marker'][1]])))
    picture = (pictures or {}).get('cover') if theme.get('coverStyle') != 'solid' else None
    page = {'company': deal.company_name, 'proposition': line, 'figures': figures, 'brokerage': deal.organization.name, 'date': f'{date.today():%B %Y}',
            'notice': SYNTHETIC if getattr(deal, 'is_synthetic', False) else (picture or {}).get('caption', ''), 'logo': ctx['logo'], 'mark': 'mark' if brand.get('logo') else None,
            'record': {**planner.record_content(ctx, ''), 'heading': 'Revenue'} if record and all((v or 0) > 0 for v in record['revenue']) else None}
    if picture:
        page.update(picture='cover', pictureShape=_shape(picture))
    elements = comp.cover(page)
    return {'kind': 'cover', 'page': None, 'style': 'j1', 'design': 'cover', 'elements': elements, 'problems': _named('cover', comp.problems(elements))}


def fit_problem(page, pictured=False, deck=()):
    """Why a page's text does not fit one slide in any design that suits it, in words for the writer; or None. The page is laid out
    as the deck will lay it out; a text written to stand beside the page's exhibits must fit with them on one slide."""
    measure.use_font('Calibri')
    ctx = {'company': '', 'record': None, 'currency': 'USD', 'exhibits': {}, 'pictures': {1: [{'name': 'page-1-1', 'size': (1600, 1200)}]} if pictured else {}, 'texts': {}, 'facts': [],
           'logo': None, 'previous': None, 'side': 'right', 'used': set()}
    together = page.get('template') in ('beside', 'chain')
    for block in [b for p in (*deck, page) for b in p.get('blocks') or [] if b.get('type') == 'exhibit'] if together else []:
        ctx['exhibits'].setdefault(block['role'], block)
    slides = planner.slides_for(1, page if together else {**page, 'blocks': []}, ctx, spread=False)
    if together and len(slides) > 1:
        return 'too long to stand with the page\'s charts on one slide: shorten every card to 20 words or fewer, and the takeaway'
    _design, _content, _elements, problems = slides[0]
    if not problems:
        return None
    name, _what = problems[0]
    return f'too long for the slide: shorten it (the {name} does not fit)'


def _named(where, problems):
    return [f'{where} {name}: {what} — shorten the text' for name, what in problems]


def _slide(kind, number, page, chosen, pages=None):
    design, content, elements, problems = chosen
    return {'kind': kind, 'page': number, 'pages': pages, 'style': 'j1', 'design': design, 'title': content.get('title') or '', 'elements': elements,
            'problems': _named(f'page {number}' if number else kind, problems), 'empty': False}


def _notice_items(text):
    items = []
    for part in [' '.join(b.split()) for b in re.split(r'\n\s*\n', text) if b.strip()]:
        title, sep, rest = part.partition(': ')
        items.append({'title': title, 'text': rest} if sep and len(title) <= 60 and not title.endswith('.') else {'title': '', 'text': part})
    return items


def _about(deal, brand):
    from .pptx_builder import _contact_rows

    rows = _contact_rows(deal, brand)
    text = [' '.join(p.split()) for p in re.split(r'\n\s*\n', brand.get('about') or '') if p.strip()]
    if not text and len(rows) < 2:
        return None
    name = brand.get('name') or deal.organization.name
    elements = comp.about({'topic': f'About {name}', 'title': 'How to take this opportunity further', 'text': text, 'contacts': rows, 'mark': 'mark' if brand.get('logo') else None})
    return {'kind': 'about', 'page': None, 'style': 'j1', 'design': 'about', 'title': f'About {name}', 'elements': elements, 'problems': _named('about', comp.problems(elements))}


def appendix_title(sections):
    """'Seller Interview — General Information · KPI Data', on one line: sections that do not fit are counted instead."""
    names = list(sections) or ['Answers']
    short = [re.split(r',|\s+and\s+|\s+&\s+', n)[0].strip() for n in names]  # "Inventory, Packaging and Warehousing" -> "Inventory"
    for found in (names, short):
        title = 'Seller Interview — ' + '  ·  '.join(found)
        if measure.text_width(title, comp.TITLE_SIZE, True) <= comp.WIDE - 1.4:
            return title
    return 'Seller Interview — ' + '  ·  '.join(short[:3])


def _appendix(group):
    """The seller's answers in two running columns, under this renderer's heading."""
    from .pptx_builder import _qa_flow

    flow = list(_qa_flow(group))
    for index, slide in enumerate(flow):
        title = appendix_title(slide['sections'])
        elements = comp.head({'topic': f'{APPENDIX}  ·  {index + 1} of {len(flow)}', 'title': title}) + slide['elements']
        yield {'kind': 'content', 'page': slide['page'], 'pages': slide['pages'], 'style': 'j1', 'design': 'appendix', 'title': title, 'elements': elements, 'problems': [], 'empty': False}


def plan_deck(deal, pages, pictures=None, brand=None, theme=None):
    """The slide plan: one dict a slide ({kind, page, design, elements, problems}), its elements placed in inches."""
    theme = theme or {}
    brand = brand if brand is not None else {'notice': '', 'about': '', 'logo': None, 'name': deal.organization.name}
    measure.use_font(theme.get('font') or 'Calibri')
    ctx = context_for(deal, pages, pictures, brand)
    plan = [_cover(deal, brand, pages, ctx, pictures, theme)]
    if brand.get('notice'):
        elements = comp.notice({'topic': 'Important notice', 'title': 'Important Notice', 'items': _notice_items(brand['notice']), 'logo': ctx['logo']})
        plan.append({'kind': 'notice', 'page': None, 'style': 'j1', 'design': 'notice', 'title': 'Important Notice', 'elements': elements, 'problems': _named('notice', comp.problems(elements))})
    sections = list(dict.fromkeys(p['section'] for p in pages if p.get('section')))
    contents = None
    if len(sections) >= 2:
        contents = {'kind': 'contents', 'page': None, 'style': 'j1', 'design': 'contents', 'title': 'Contents', 'elements': [], 'problems': []}
        plan.append(contents)
    about, entries, current, flowed = _about(deal, brand), [], None, set()

    def close_with_about():
        nonlocal about
        if about:
            entries.append({'name': about['title'], 'page': len(plan) + 1, 'pages': []})
            plan.append(about)
            about = None
    for number, page in enumerate(pages, start=1):
        if number in flowed:
            continue
        section = page.get('section')
        if section == APPENDIX:
            close_with_about()
        if section and section != current:
            current = section
            entries.append({'name': section, 'page': len(plan) + 1, 'pages': []})
        if (page.get('layout') or '') == 'qa':
            group = [(number, page)]
            for later, following in enumerate(pages[number:], start=number + 1):
                if following.get('layout') != 'qa' or following.get('section') != section:
                    break
                group.append((later, following))
            flowed |= {n for n, _p in group}
            plan += list(_appendix(group))
            continue
        empty = not (page.get('body') or '').strip() and not page.get('blocks') and not page.get('points')
        body = page
        if page.get('points') and not (page.get('body') or '').strip().startswith('##'):  # numbered points of an older version
            body = {**page, 'body': '## Cards\n' + '\n'.join(f"• {p['title']}: {p['text']}" for p in page['points'])}
        for chosen in planner.slides_for(number, body, ctx):
            plan.append({**_slide('content', number, page, chosen), 'empty': empty})
        if entries and page.get('title') and section != APPENDIX:
            entries[-1]['pages'].append(page['title'])
    close_with_about()
    if contents is not None:
        elements = comp.contents({'topic': 'Contents', 'title': deal.company_name, 'text': 'Confidential Information Memorandum', 'entries': entries})
        contents.update(elements=elements, problems=_named('contents', comp.problems(elements)))
    label = SYNTHETIC_FIGURES if getattr(deal, 'is_synthetic', False) else (brand.get('footer') or 'Confidential')
    estimates = {n for n, p in enumerate(pages, start=1) if p.get('estimates') and p.get('section') != APPENDIX}
    focus = {'cover': ((pictures or {}).get('cover') or {}).get('focus')}
    focus.update({f'page-{n}-{i}': item.get('focus') for n, items in ((pictures or {}).get('pages') or {}).items() for i, item in enumerate(items, start=1)})
    sizes = _picture_sizes(pictures, brand)
    for index, slide in enumerate(plan):
        for element in slide['elements']:
            if element['role'] == 'photo' and focus.get(element['picture']):
                element['focus'] = focus[element['picture']]
        if slide['kind'] == 'cover':
            continue
        slide['elements'] += comp.footer(index + 1, deal.company_name, deal.organization.name, f'{label}   |   {OWN_FIGURES}' if slide.get('page') in estimates and not _says_whose(slide) else label, 'mark' if brand.get('logo') else None,
                                         dark=_dark(slide), dark_from=_dark_from(slide))
        slide['problems'] += _soft_pictures(slide, sizes)
    for slide in plan:  # where each picture really is in its box, for the checks of the rendered page
        for e in slide['elements']:
            if e['role'] == 'photo' and e['picture'] in sizes:
                x, y, w, h = picture_box(sizes[e['picture']], e['w'], e['h'], bool(e.get('whole')))[:4]
                e['shown'] = [round(v, 3) for v in (e['x'] + {'right': e['w'] - w, 'left': 0}.get(e.get('align'), x), e['y'] + y, w, h)] if e.get('whole') else [e['x'], e['y'], e['w'], e['h']]
    return plan


def _dark(slide):
    """The width of the dark area the footer's first part stands on."""
    if slide['design'] == 'rail':
        rail = next(e for e in slide['elements'] if e['name'] == 'rail')
        return rail['w'] if rail['x'] < 1 else 0.0
    return comp.DARK_LEFT.get(slide['design'], 0.0)


def _dark_from(slide):
    """Where a rail on the right begins, or None."""
    rail = next((e for e in slide['elements'] if e['name'] == 'rail'), None)
    return rail['x'] if rail and rail['x'] > 1 else None


def _says_whose(slide):
    """Whether an exhibit's source line on the slide already says whose figures these are."""
    return any(e['role'] == 'words' and 'source' in e['name'] and 'anagement' in e['text'] for e in slide['elements'])


def picture_bytes(pictures, brand):
    """{name: bytes} of every picture the plan's elements name."""
    data = _pictures(pictures)[1]
    if brand and brand.get('logo'):
        data['mark'] = brand['logo']
    return data


def _picture_sizes(pictures, brand):
    sizes = {k: v['size'] for k, v in (pictures or {}).items() if k in ('cover', 'logo') and v}
    for number, items in ((pictures or {}).get('pages') or {}).items():
        sizes.update({f'page-{number}-{i}': item['size'] for i, item in enumerate(items, start=1)})
    if brand.get('logoSize'):
        sizes['mark'] = brand['logoSize']
    return sizes


def _soft_pictures(slide, sizes):
    found = []
    for e in slide['elements']:
        if e['role'] == 'photo' and e['picture'] in sizes and e['picture'] not in ('logo', 'mark'):
            dpi = picture_dpi(sizes[e['picture']], e['w'], e['h'], bool(e.get('whole')))
            if dpi < MIN_DPI:
                found.append(f'image is too small to print sharply ({dpi:.0f} dpi at its size on the slide): replace it with a larger one')
    return found


def findings(slide):
    """What the plan itself shows to be wrong with a slide: text that does not fit, and texts over each other."""
    found = list(slide.get('problems') or [])
    where = f"page {slide['page']}" if slide.get('page') else slide['kind']
    found += [f'{where} {a}: overlaps {b}' for a, b in comp.colliding(slide['elements'])]
    return found


def deck_findings(plan):
    """[(page, message)] about the deck as a whole: the same layout on two pages running, one exhibit shown twice, and a chart or a
    table of figures that does not say what they rest on."""
    found, seen, before = [], {}, None
    for slide in plan:
        number, design = slide.get('page'), slide['design']
        if slide['kind'] != 'content' or design == 'appendix':
            before = None
            continue
        looks = (design, tuple(sorted(f"{e['name'].split()[0]} {e['role']} {e.get('kind', '')} {len(e.get('categories') or [])}" for e in slide['elements'] if e['role'] in ('graph', 'grid', 'free', 'photo'))))
        if looks == before and design not in REPEATS:
            found.append((number, f'Page {number} has the same layout as the page before it. Add or remove a point so it reads differently, or join the two pages.'))
        before = looks
        for e in slide['elements']:
            if e['role'] != 'graph':
                continue
            values = tuple((s['name'], tuple(s['values'])) for s in e['series'])
            what = (tuple(e['categories']), values)
            if seen.get(what) not in (None, number) and design not in SUMMARIES and len(e['categories']) > 1:
                found.append((number, f'Page {number} shows the same chart as page {seen[what]}. Keep it on the page it explains.'))
            seen.setdefault(what, number if design not in SUMMARIES else None)
        if any(e['role'] == 'graph' for e in slide['elements']) and not any(e['role'] == 'words' and NAMED_NOTE.search(e['name']) and e['text'].strip() for e in slide['elements']):
            found.append((number, f'Page {number} has a chart without a line saying where its figures come from.'))
    return found


REPEATS = {'columns', 'rows', 'schedule'}  # a long text or table goes on in the design it began in
SUMMARIES = {'executive', 'highlights'}  # they repeat the record on purpose
NAMED_NOTE = re.compile(r'source')
