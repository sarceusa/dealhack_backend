"""Images in the CIM (IMG-01 / IMG-02).

Supplied and authorized company imagery is placed on the cover or a content page. Every placed image carries a
provenance record (source and licence note) kept privately on the file; it is never printed in the CIM. Free-stock
search needs an image provider and is not connected yet.
"""
import io

from PIL import Image, UnidentifiedImageError

from deals.models import StoredFile
from deals.storage import file_path

SOURCES = {'company_supplied': 'Company supplied', 'licensed': 'Licensed (free or paid)', 'other': 'Other, authorized'}
# Minimum pixels so the picture stays sharp at slide size (cover is a 7.1 x 7.5 in panel, a page picture 4.4 x 5.2 in).
MIN_SIZE = {'cover': (1000, 900), 'page': (700, 800)}
# Width / height of the slot each picture is cropped to.
ASPECT = {'cover': 7.133 / 7.5, 'page': 4.4 / 5.2}


class ImageError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def slot_kind(use):
    return 'cover' if use == 'cover' else 'page'


def parse_use(use, page_count):
    """'' (not used), 'cover' or 'page:<n>' with 1 <= n <= page_count."""
    use = str(use or '').strip()
    if use in ('', 'cover'):
        return use
    if use.startswith('page:') and use[5:].isdigit() and 1 <= int(use[5:]) <= max(page_count, 1):
        return use
    raise ImageError('Use must be the cover or a page number of the CIM')


def open_image(stored):
    try:
        with Image.open(file_path(stored)) as image:
            image.load()
            return image.convert('RGB')
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise ImageError(f'{stored.original_name or "The file"} is not a readable image') from exc


def set_placement(deal, stored, use, source, note, page_count):
    """Validate and save where an image goes and its provenance. One image per slot: the previous one is cleared."""
    if stored.category != StoredFile.Category.IMAGE or stored.deleted_at:
        raise ImageError('Choose an uploaded image')
    use = parse_use(use, page_count)
    source = str(source or '').strip()
    note = ' '.join(str(note or '').split())[:120]
    if use:
        if source not in SOURCES:
            raise ImageError('Say where the image comes from (company supplied, licensed or other authorized source)')
        image = open_image(stored)
        need = MIN_SIZE[slot_kind(use)]
        if image.width < need[0] or image.height < need[1]:
            raise ImageError(f'The image is {image.width}x{image.height} px; use one at least {need[0]}x{need[1]} px '
                             f'so it stays sharp on the {"cover" if use == "cover" else "page"}')
        StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, cim_use=use).exclude(id=stored.id) \
            .update(cim_use=None)
    stored.cim_use = use or None
    if source:
        stored.source_platform = source
    stored.license_name = note or stored.license_name
    stored.save(update_fields=['cim_use', 'source_platform', 'license_name', 'updated_at'])
    return stored


def placed(deal):
    """{'cover': StoredFile | None, 'pages': {n: StoredFile}} for live images with a CIM placement."""
    result = {'cover': None, 'pages': {}}
    for stored in StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                            cim_use__isnull=False).order_by('created_at'):
        if stored.cim_use == 'cover':
            result['cover'] = stored
        elif stored.cim_use.startswith('page:') and stored.cim_use[5:].isdigit():
            result['pages'][int(stored.cim_use[5:])] = stored
    return result


def signature(deal):
    """Stable description of the placed images, part of the CIM input hash (changing one makes a new version)."""
    found = placed(deal)
    items = [('cover', str(found['cover'].id), found['cover'].sha256 or '')] if found['cover'] else []
    items += [(f'page:{n}', str(s.id), s.sha256 or '') for n, s in sorted(found['pages'].items())]
    return items


def _crop(image, aspect):
    width, height = image.size
    if width / height > aspect:
        new_width = int(height * aspect)
        left = (width - new_width) // 2
        return image.crop((left, 0, left + new_width, height))
    new_height = int(width / aspect)
    top = (height - new_height) // 2
    return image.crop((0, top, width, top + new_height))


def prepare(deal, page_count):
    """Cropped JPEG bytes for the slide builder: {'cover': bytes | None, 'pages': {n: bytes}} plus problems found."""
    found = placed(deal)
    out, problems = {'cover': None, 'pages': {}}, []
    slots = ([('cover', None, found['cover'])] if found['cover'] else []) + \
            [('page', n, s) for n, s in sorted(found['pages'].items())]
    for kind, number, stored in slots:
        if number is not None and number > page_count:
            continue  # the page no longer exists; the image simply is not placed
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
