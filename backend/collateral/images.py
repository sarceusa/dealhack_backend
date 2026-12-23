"""Images in the CIM (IMG-01 / IMG-02).

Supplied and authorized company imagery is placed on the cover or a content page. Every placed image carries a
provenance record (source and licence note) kept privately on the file; it is never printed in the CIM. Free stock
photos come from Unsplash (collateral.stock, D52); only that flow sets the source 'unsplash'.
"""
import io
import re

from PIL import Image, ImageOps, UnidentifiedImageError

from deals.models import StoredFile
from deals.storage import file_path

# Uploaded pictures (category 'image'), used in the CIM and in the Seller Interview.
PICTURE_FORMATS = {'.jpg': ('JPEG', 'image/jpeg'), '.jpeg': ('JPEG', 'image/jpeg'), '.png': ('PNG', 'image/png')}
MAX_SIDE = 4000

SOURCES = {'company_supplied': 'Company supplied', 'licensed': 'Licensed (free or paid)', 'other': 'Other, authorized',
           'unsplash': 'Free stock (Unsplash)', 'generated': 'AI-generated image', 'company_website': 'Company website'}
# Minimum pixels so the picture stays sharp at slide size (the cover photo fills 6.7 x 7.5 in, a page picture is
# 4.4 x 5.2 in).
MIN_SIZE = {'cover': (900, 500), 'page': (360, 240), 'logo': (200, 60)}  # (how sharp it is at its size on the slide: deck._soft_pictures)
# Width / height of the slot each picture is cropped to.
# The cover photo fills the cover's right part (pptx_builder.COVER_PICTURE, renderer i1); page photos sit beside text.
ASPECT = {'cover': (13.333 - 6.6) / 7.5, 'page': 4.4 / 5.2}


class ImageError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def clean_picture(data, ext):
    """Check an uploaded picture and save it again: the camera's rotation applied to the pixels, every piece of
    metadata (location, camera, comments) left out, at most MAX_SIDE pixels a side. Returns (bytes, mime type)."""
    if ext not in PICTURE_FORMATS:
        raise ImageError('Pictures must be .jpg or .png files')
    fmt, mime = PICTURE_FORMATS[ext]
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as original:
            original.load()
            image = ImageOps.exif_transpose(original)
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            if fmt == 'JPEG':
                image = image.convert('RGB')
            elif image.mode not in ('RGB', 'RGBA', 'L', 'LA'):
                image = image.convert('RGBA')
            image.info = {}  # no EXIF, ICC or text chunks are written back
            out = io.BytesIO()
            image.save(out, fmt, **({'quality': 90, 'optimize': True} if fmt == 'JPEG' else {'optimize': True}))
    except Exception as exc:  # Pillow raises several types (OSError, SyntaxError, DecompressionBombError, ...)
        raise ImageError('The file is not a readable picture (.jpg or .png)') from exc
    return out.getvalue(), mime


def picture_size(stored):
    """(width, height) in pixels, from the file's header."""
    try:
        with Image.open(file_path(stored)) as image:
            return image.size
    except (OSError, UnidentifiedImageError, ValueError):
        return None


LOGO = 'logo'  # the company's own logo: on the cover and at the head of its pages
MAX_ON_PAGE = 4
MARK = re.compile(r'#([2-4])$')  # a page's second to fourth picture: 'key:<key>#2'


def slot_kind(use):
    return use if use in ('cover', LOGO) else 'page'


def page_need():
    """(width, height) in pixels a page photo needs: it fills a tall panel beside the text (compositions.PHOTO), cropped to it,
    at the sharpness the deck draws a page picture at (compositions.SHARP); a softer one is left out of the slide."""
    import math

    from .compositions import PHOTO, SHARP

    return math.ceil(PHOTO[0] * SHARP), math.ceil(PHOTO[1] * SHARP)


def too_small(size):
    """Why a picture is too soft for a page, with the size it needs."""
    from .compositions import PHOTO
    from .drawing import picture_dpi

    need = page_need()
    return (f'{size[0]}x{size[1]} px: a page photo fills a tall panel beside the text, where this one would print at '
            f'{round(picture_dpi(size, *PHOTO, False))} dpi; a page photo needs at least {need[0]}x{need[1]} px')


def sharp_enough(size, use):
    """Whether a picture of `size` shows sharply where `use` puts it (the cover and the logo have their own rules)."""
    if slot_kind(use) != 'page':
        return True
    from .compositions import PHOTO, SHARP
    from .drawing import picture_dpi

    return bool(size and size[0] and size[1]) and picture_dpi(size, *PHOTO, False) >= SHARP


def page_number(use, pages):
    """The 1-based page a placement points at in `pages`, or None. 'key:<key>' follows the page with that key
    wherever it moves; 'page:<n>' (pages without a key, and placements made before keys) is the n-th page."""
    use = MARK.sub('', str(use or ''))
    if use.startswith('key:'):
        return next((n for n, p in enumerate(pages, start=1) if p.get('key') == use[4:]), None)
    if use.startswith('page:') and use[5:].isdigit() and 1 <= int(use[5:]) <= len(pages):
        return int(use[5:])
    return None


def parse_use(use, pages):
    """'' (not used), 'cover', or the page it goes on as 'key:<key>' (a page with a key) or 'page:<n>'. Only text
    pages take a picture."""
    from .pptx_builder import PICTURE_LAYOUTS, _layout

    use = str(use or '').strip()
    if use in ('', 'cover', LOGO):
        return use
    number, mark = page_number(use, pages), MARK.search(use)
    if number is None:
        raise ImageError('Use must be the cover or a page of the CIM')
    page = pages[number - 1]
    if _layout(page) not in PICTURE_LAYOUTS:
        raise ImageError(f'Page {number} ({page.get("title") or "untitled"}) shows figures or a table; put the picture on a '
                         'text page or the cover')
    return (f'key:{page["key"]}' if page.get('key') else f'page:{number}') + (mark.group(0) if mark else '')


def use_label(use, pages):
    """Where a placement shows, for notices: 'the cover' or 'page 3 (Products & Services)'."""
    if use == 'cover':
        return 'the cover'
    if use == LOGO:
        return 'the cover and the head of each page (company logo)'
    number = page_number(use, pages)
    if number is None:
        return 'a page that is no longer in the CIM'
    title = pages[number - 1].get('title')
    return f'page {number}' + (f' ({title})' if title else '')


def open_image(stored, keep_alpha=False):
    try:
        with Image.open(file_path(stored)) as image:
            image.load()
            if keep_alpha and (image.mode in ('RGBA', 'LA') or 'transparency' in image.info):
                return image.convert('RGBA')
            return image.convert('RGB')
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise ImageError(f'{stored.original_name or "The file"} is not a readable image') from exc


def set_placement(deal, stored, use, source, note, pages):
    """Validate and save where an image goes and its provenance. One image per slot: the previous one is cleared."""
    if stored.category != StoredFile.Category.IMAGE or stored.deleted_at:
        raise ImageError('Choose an uploaded image')
    use = parse_use(use, pages)
    source = str(source or '').strip()
    note = ' '.join(str(note or '').split())[:120]
    if source == 'unsplash' and stored.source_platform != 'unsplash':
        raise ImageError('Only photos added from the free stock search come from Unsplash')
    if stored.source_platform == 'unsplash' and source and source != 'unsplash':
        raise ImageError('This photo came from Unsplash; its source stays "Free stock (Unsplash)"')
    if source == 'generated' and stored.source_platform != 'generated':
        raise ImageError('Only images DealHack generated are "AI-generated"')
    if stored.source_platform == 'generated' and source and source != 'generated':
        raise ImageError('This image was generated by AI; its source stays "AI-generated image"')
    if use:
        if source not in SOURCES:
            raise ImageError('Say where the image comes from (company supplied, licensed or other authorized source)')
        image = open_image(stored)
        need = MIN_SIZE[slot_kind(use)]
        if image.width < need[0] or image.height < need[1]:
            raise ImageError(f'The image is {image.width}x{image.height} px; use one at least {need[0]}x{need[1]} px '
                             f'so it stays sharp on the {"cover" if use == "cover" else "page"}')
        if not sharp_enough(image.size, use):  # the deck would leave it out of the slide (D94)
            raise ImageError(f'The image is {too_small(image.size)}. Use a bigger picture, or put this one on the cover if it is large enough.')
        number = page_number(use, pages)
        mark = (MARK.search(use) or [''])[0]
        taken = [use] + ([f'page:{number}{mark}', f'key:{pages[number - 1].get("key")}{mark}'] if number else [])
        StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, cim_use__in=taken).exclude(id=stored.id) \
            .update(cim_use=None)
    previous = stored.cim_use
    stored.cim_use = use or None
    if source:
        stored.source_platform = source
    stored.license_name = note or stored.license_name
    stored.save(update_fields=['cim_use', 'source_platform', 'license_name', 'updated_at'])
    if use:
        mark_emptied(deal, use, False)
    elif previous:
        mark_emptied(deal, previous, True)  # the broker took the picture off: the CIM leaves this place empty (D93)
    return stored


# Places the broker emptied (a picture taken off or its file deleted): automatic pictures leave them empty (D93).
EMPTIED = 'pictureSlotsEmptied'


def research_of(deal):
    """The deal's auto_research as stored now (another step may have changed it since `deal` was read)."""
    stored = type(deal).objects.filter(id=deal.id).values_list('auto_research', flat=True).first()
    return dict(stored or {})


def mark_emptied(deal, slot, emptied):
    """Record that `slot` was emptied by the broker (`emptied`), or filled again."""
    record = research_of(deal)
    slots = [s for s in record.get(EMPTIED) or [] if s != slot] + ([slot] if emptied else [])
    if slots == (record.get(EMPTIED) or []):
        return
    record[EMPTIED] = slots
    type(deal).objects.filter(id=deal.id).update(auto_research=record)
    deal.auto_research = record


def _placements(deal):
    return StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                     cim_use__isnull=False).order_by('created_at')


def placed(deal, pages):
    """{'cover': StoredFile | None, 'pages': {n: StoredFile}} for live images placed on the cover or on a page of
    `pages` (a placement whose page is gone is not shown)."""
    result = {'cover': None, 'pages': {}, 'logo': None, 'more': {}}
    for stored in _placements(deal):
        if stored.cim_use in ('cover', LOGO):
            result[stored.cim_use] = stored
            continue
        number, mark = page_number(stored.cim_use, pages), MARK.search(stored.cim_use)
        if number is not None and mark:
            result['more'].setdefault(number, {})[int(mark.group(1))] = stored
        elif number is not None:
            result['pages'][number] = stored
    for number, extra in result['more'].items():  # a page whose first picture was taken away: the next one leads
        if number not in result['pages']:
            result['pages'][number] = extra.pop(min(extra))
    result['more'] = {n: [extra[i] for i in sorted(extra)] for n, extra in result['more'].items() if extra}
    return result


def pictures_of(deal, pages):
    """(prepared pictures, problems) for the slides: {'cover', 'logo': picture | None, 'pages': {n: [picture]}} with a picture
    as {'data', 'size', 'alpha', 'caption'}, in its own proportions. A stock or generated picture is refused where a buyer would
    take it for the company's own product or premises."""
    found, problems, shown = placed(deal, pages), [], []
    out = {'cover': None, 'logo': None, 'pages': {}}

    def ready(stored, number):
        try:
            image = open_image(stored, keep_alpha=True)
        except ImageError as exc:
            problems.append((number, f'image not placed: {exc}. The page is drawn without it; upload the picture again.'))
            return None
        same = looks_like(stored, shown)
        if same:
            problems.append((number, 'image shown twice: the same picture is already on another page; replace one of them'))
        shown.append(stored)
        focus = focus_of(stored)
        image.thumbnail((2400, 2400))
        buffer = io.BytesIO()
        alpha = image.mode == 'RGBA' and image.getchannel('A').getextrema()[0] < 250
        image.save(buffer, 'PNG') if alpha else image.convert('RGB').save(buffer, 'JPEG', quality=90)
        return {'data': buffer.getvalue(), 'size': image.size, 'alpha': alpha, 'focus': focus, 'caption': CAPTIONS.get(stored.source_platform, ''),
                'file': str(stored.id), 'name': stored.original_name or 'A picture'}
    if found['cover']:
        out['cover'] = ready(found['cover'], None)
    if found['logo']:
        out['logo'] = ready(found['logo'], None)
    for number, first in sorted(found['pages'].items()):
        for stored in [first, *found['more'].get(number, [])]:
            if stored.source_platform in ('generated', 'unsplash') and pages[number - 1].get('key') in OWN_ONLY:
                problems.append((number, f'image not placed: a {"stock" if stored.source_platform == "unsplash" else "generated"} picture here would pass for the company\'s own '
                                         'product or premises. Use a picture supplied by the company.'))
                continue
            picture = ready(stored, number)
            if picture:
                out['pages'].setdefault(number, []).append(picture)
    return out, problems


def signature(deal):
    """Stable description of the placed images, part of the CIM input hash (changing one makes a new version)."""
    def order(item):
        use = item[0]
        numbered = use.startswith('page:') and use[5:].isdigit()
        return use != 'cover', not numbered, int(use[5:]) if numbered else 0, use

    return sorted(((stored.cim_use, str(stored.id), (stored.sha256 or '') + (
        ':' + stored.provenance['focus'] if isinstance(stored.provenance, dict) and isinstance(stored.provenance.get('focus'), str)
        else '')) for stored in _placements(deal)), key=order)


# ---- placed pictures the deck does not draw (D94) ----------------------------------------------------------------------------

# What fills a page's slide so no picture fits beside it (collateral.planner.text_designs draws a photo only beside points).
FILLS = (('table', 'a table'), ('stats', 'a set of figures'), ('steps', 'a list of steps'), ('chart', 'a chart'), ('timeline', 'a timeline'))
REWRITE = 'Press REGENERATE CIM to rewrite the page to stand beside its picture, or place the picture on a text page'


def why_not_shown(picture, page, index):
    """Why the deck did not draw the `index`-th picture of `page` (a prepared picture: {'size', ...})."""
    from .planner import _modules

    if not sharp_enough(picture['size'], 'page'):
        return f'too small. It is {too_small(picture["size"])}'
    m = _modules(page.get('body') or '')
    fill = next((name for key, name in FILLS if m.get(key)), None)
    if fill:
        return f'the page is written as {fill}, which fills the slide and leaves no room for a picture. {REWRITE}'
    if index > 1:
        return 'the page shows one picture beside its text. Place this one on another text page'
    if len(m.get('cards') or m.get('paragraphs') or []) > 6:
        return f'the page has more points than fit beside a picture. {REWRITE}'
    return f'the page is drawn in a layout without room for a picture. {REWRITE}'


def unshown(deal, pages, pictures, plan):
    """{page number: [{'file', 'name', 'reason'}]} of the placed page pictures the plan does not draw. `pictures` is what
    pictures_of prepared (each with its 'file' and 'name'); the plan names them 'page-<n>-<i>' (collateral.deck)."""
    drawn = {e.get('picture') for slide in plan for e in slide.get('elements') or [] if e.get('role') == 'photo'}
    found = {}
    for number, items in sorted((pictures.get('pages') or {}).items()):
        for index, item in enumerate(items, start=1):
            if f'page-{number}-{index}' not in drawn:
                found.setdefault(number, []).append({'file': item['file'], 'name': item['name'],
                                                     'reason': why_not_shown(item, pages[number - 1], index)})
    return found


def _version_pages(cim):
    return [p for p in cim.pages or [] if isinstance(p, dict)]


def _place(use, pages):
    return use if use in ('cover', LOGO) else page_number(use, pages)


def changed_places(deal, cim):
    """The places (a page number, 'cover' or 'logo') whose pictures differ from the ones `cim` was drawn with (D97)."""
    pages, then, now = _version_pages(cim), {}, {}
    for entries, out in ((cim.images or [], then), (signature(deal), now)):
        for entry in entries:
            out.setdefault(_place(entry[0], pages), []).append(list(entry))
    return {place for place in set(then) | set(now) if place is not None and sorted(then.get(place, [])) != sorted(now.get(place, []))}


def pending_pictures(deal, cim):
    """Ids of the placed pictures on a place changed since `cim` was drawn: not in the CIM as placed until applied (D97)."""
    pages, changed = _version_pages(cim), changed_places(deal, cim)
    return sorted(str(entry[1]) for entry in signature(deal) if _place(entry[0], pages) in changed)


def unshown_pictures(deal, cim):
    """{file id: reason} of the placed pictures this version does not show. A version's reason holds while the pictures on
    its page are the ones it was drawn with (D97); on a changed page, and for a version drawn before the reasons were kept
    (its pages have no 'unshown'), only a picture's size says it will not show."""
    pages = _version_pages(cim)
    kept = {u['file']: u['reason'] for p in pages for u in p.get('unshown') or []} if any('unshown' in p for p in pages) else None
    changed = changed_places(deal, cim)
    found, out = placed(deal, pages), {}
    for number, first in found['pages'].items():
        for stored in [first, *found['more'].get(number, [])]:
            if kept is not None and number not in changed:
                if str(stored.id) in kept:
                    out[str(stored.id)] = kept[str(stored.id)]
                continue
            size = picture_size(stored)
            if size and not sharp_enough(size, 'page'):
                out[str(stored.id)] = f'too small. It is {too_small(size)}'
    return out


# The part of a picture that must stay in view when it is cropped, as shares of its width and height.
FOCUS = {'center': (0.5, 0.5), 'top': (0.5, 0.0), 'bottom': (0.5, 1.0), 'left': (0.0, 0.5), 'right': (1.0, 0.5)}
MIN_DPI = 110  # below this a picture looks soft on a slide and in print
SLOT_INCHES = {'cover': (6.73, 7.5), 'page': (4.4, 5.2)}


def focus_of(stored):
    """(x, y) of the picture's focal point: the broker's choice, else its centre."""
    point = (stored.provenance or {}).get('focus') if isinstance(stored.provenance, dict) else None
    if isinstance(point, str):
        return FOCUS.get(point, FOCUS['center'])
    return FOCUS['center']


def set_focus(stored, name):
    if name not in FOCUS:
        raise ImageError(f'Focus must be one of {", ".join(FOCUS)}')
    stored.provenance = {**(stored.provenance or {}), 'focus': name}
    stored.save(update_fields=['provenance', 'updated_at'])
    return stored


def _crop(image, aspect, focus=(0.5, 0.5)):
    width, height = image.size
    if width / height > aspect:
        new_width = int(height * aspect)
        left = min(max(0, int(width * focus[0] - new_width / 2)), width - new_width)
        return image.crop((left, 0, left + new_width, height))
    new_height = int(width / aspect)
    top = min(max(0, int(height * focus[1] - new_height / 2)), height - new_height)
    return image.crop((0, top, width, top + new_height))


def _look(stored):
    """A 64-bit fingerprint of how a picture looks (the brightness steps of a 9 x 8 thumbnail), or None."""
    try:
        with Image.open(file_path(stored)) as image:
            small = list(image.convert('L').resize((9, 8)).getdata())
    except (OSError, UnidentifiedImageError, ValueError):
        return None
    return sum(1 << (row * 8 + column) for row in range(8) for column in range(8)
               if small[row * 9 + column] > small[row * 9 + column + 1])


def looks_like(stored, others):
    """The first of `others` that is the same picture, also resized or saved again, or None."""
    mine = None
    for other in others:
        if other.id == stored.id:
            continue
        if other.sha256 and other.sha256 == stored.sha256:
            return other
        mine = _look(stored) if mine is None else mine
        theirs = _look(other)
        # a plain picture has almost no steps: only an exact file match counts for it
        if mine and theirs and bin(mine).count('1') > 8 and bin(mine ^ theirs).count('1') <= 4:
            return other
    return None


# Pages about the company's own products, people and premises: only its own (or licensed) pictures.
# The customers page may show customers of the category, captioned "Illustrative image" (D93).
OWN_ONLY = {'products-services', 'operations-team', 'suppliers-inventory', 'business-overview', 'sales-channels-fulfillment'}
CAPTIONS = {'unsplash': 'Illustrative image', 'generated': 'Illustrative image'}
