"""Images in the CIM (IMG-01 / IMG-02).

Supplied and authorized company imagery is placed on the cover or a content page. Every placed image carries a
provenance record (source and licence note) kept privately on the file; it is never printed in the CIM. Free stock
photos come from Unsplash (collateral.stock, D52); only that flow sets the source 'unsplash'.
"""
import io

from PIL import Image, ImageOps, UnidentifiedImageError

from deals.models import StoredFile
from deals.storage import file_path

# Uploaded pictures (category 'image'), used in the CIM and in the Seller Interview.
PICTURE_FORMATS = {'.jpg': ('JPEG', 'image/jpeg'), '.jpeg': ('JPEG', 'image/jpeg'), '.png': ('PNG', 'image/png')}
MAX_SIDE = 4000

SOURCES = {'company_supplied': 'Company supplied', 'licensed': 'Licensed (free or paid)', 'other': 'Other, authorized',
           'unsplash': 'Free stock (Unsplash)', 'generated': 'AI-generated image'}
# Minimum pixels so the picture stays sharp at slide size (the cover fills the 13.3 x 7.5 in slide, a page picture is
# 4.4 x 5.2 in).
MIN_SIZE = {'cover': (1500, 840), 'page': (700, 800)}
# Width / height of the slot each picture is cropped to.
ASPECT = {'cover': 13.333 / 7.5, 'page': 4.4 / 5.2}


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


def slot_kind(use):
    return 'cover' if use == 'cover' else 'page'


def page_number(use, pages):
    """The 1-based page a placement points at in `pages`, or None. 'key:<key>' follows the page with that key
    wherever it moves; 'page:<n>' (pages without a key, and placements made before keys) is the n-th page."""
    use = str(use or '')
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
    if use in ('', 'cover'):
        return use
    number = page_number(use, pages)
    if number is None:
        raise ImageError('Use must be the cover or a page of the CIM')
    page = pages[number - 1]
    if _layout(page) not in PICTURE_LAYOUTS:
        raise ImageError(f'Page {number} ({page.get("title") or "untitled"}) shows figures or a table; put the picture on a '
                         'text page or the cover')
    return f'key:{page["key"]}' if page.get('key') else f'page:{number}'


def use_label(use, pages):
    """Where a placement shows, for notices: 'the cover' or 'page 3 (Products & Services)'."""
    if use == 'cover':
        return 'the cover'
    number = page_number(use, pages)
    if number is None:
        return 'a page that is no longer in the CIM'
    title = pages[number - 1].get('title')
    return f'page {number}' + (f' ({title})' if title else '')


def open_image(stored):
    try:
        with Image.open(file_path(stored)) as image:
            image.load()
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
        number = page_number(use, pages)
        taken = [use] + ([f'page:{number}', f'key:{pages[number - 1].get("key")}'] if number else [])
        StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, cim_use__in=taken).exclude(id=stored.id) \
            .update(cim_use=None)
    stored.cim_use = use or None
    if source:
        stored.source_platform = source
    stored.license_name = note or stored.license_name
    stored.save(update_fields=['cim_use', 'source_platform', 'license_name', 'updated_at'])
    return stored


def _placements(deal):
    return StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                     cim_use__isnull=False).order_by('created_at')


def placed(deal, pages):
    """{'cover': StoredFile | None, 'pages': {n: StoredFile}} for live images placed on the cover or on a page of
    `pages` (a placement whose page is gone is not shown)."""
    result = {'cover': None, 'pages': {}}
    for stored in _placements(deal):
        if stored.cim_use == 'cover':
            result['cover'] = stored
            continue
        number = page_number(stored.cim_use, pages)
        if number is not None:
            result['pages'][number] = stored
    return result


def signature(deal):
    """Stable description of the placed images, part of the CIM input hash (changing one makes a new version)."""
    def order(item):
        use = item[0]
        numbered = use.startswith('page:') and use[5:].isdigit()
        return use != 'cover', not numbered, int(use[5:]) if numbered else 0, use

    return sorted(((stored.cim_use, str(stored.id), stored.sha256 or '') for stored in _placements(deal)), key=order)


def _crop(image, aspect):
    width, height = image.size
    if width / height > aspect:
        new_width = int(height * aspect)
        left = (width - new_width) // 2
        return image.crop((left, 0, left + new_width, height))
    new_height = int(width / aspect)
    top = (height - new_height) // 2
    return image.crop((0, top, width, top + new_height))


def prepare(deal, pages):
    """Cropped JPEG bytes for the slide builder: {'cover': bytes | None, 'pages': {n: bytes}} plus problems found.
    A picture whose page is no longer in the CIM is simply not placed."""
    found = placed(deal, pages)
    out, problems = {'cover': None, 'pages': {}}, []
    slots = ([('cover', None, found['cover'])] if found['cover'] else []) + \
            [('page', n, s) for n, s in sorted(found['pages'].items())]
    for kind, number, stored in slots:
        try:
            image = _crop(open_image(stored), ASPECT[kind])
        except ImageError as exc:
            problems.append((number, f'image not placed: {exc}'))
            continue
        image.thumbnail((2000, 2000))
        buffer = io.BytesIO()
        image.save(buffer, 'JPEG', quality=88)
        if kind == 'cover':
            out['cover'] = buffer.getvalue()
        else:
            out['pages'][number] = buffer.getvalue()
    return out, problems
