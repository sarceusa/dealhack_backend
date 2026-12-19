"""Pictures the CIM picks by itself (D79, IMG-01/02): the cover and a few text pages get a picture when the broker has
not placed one, so a first CIM looks finished.

For each empty slot, in this order:
1. the client's own pictures on the deal whose source the broker has stated (company supplied, licensed, other);
2. a free Unsplash photo (collateral.stock) found with the business type and the page's topic: never the company's
   name, website or owner (stock.search refuses those), credited and its download reported as Unsplash requires;
3. an AI-generated image (operations.ai.generate_image) from the business type and the topic only, recorded with
   its cost; its source stays "AI-generated image".
It runs once per deal (the first time the CIM is written): a picture the broker later replaces or removes is never
put back. A problem with one picture never stops the CIM; that slot simply stays empty.
"""
import logging

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile

from dealhack.services.jobs import create_job
from deals.models import StoredFile
from operations.ai import AiBlocked, generate_image
from operations.models import Job

from . import images, stock

logger = logging.getLogger(__name__)

KIND = 'cim_pictures'
GENERATE_KIND = 'image_generate'
DECLARED = ('company_supplied', 'licensed', 'other')
MAX_PAGE_PICTURES = 5
# Text pages that take a picture, in the order they get one, with the topic the picture shows.
TOPICS = {'business-overview': 'workplace', 'products-services': 'products', 'operations-team': 'team at work',
          'customers-market': 'customers', 'industry-market': 'industry', 'reason-for-sale-transition': 'business handshake'}


def _slots(pages):
    """['cover', 'key:<key>' ...]: the cover, then up to MAX_PAGE_PICTURES text pages that can show a picture (not the
    Executive Summary beside its snapshot, nor numbered points)."""
    keys = [p['key'] for p in pages if p.get('key') in TOPICS and (p.get('layout') or 'text') == 'text'
            and not p.get('points') and not p.get('snapshot')]
    keys.sort(key=list(TOPICS).index)
    return ['cover'] + [f'key:{key}' for key in keys[:MAX_PAGE_PICTURES]]


def _subject(deal):
    """The business in generic words (its type, identifiers removed), for searches and prompts."""
    words = stock.suggested_query(deal)
    return words if words and words != 'other' else 'small business'


def _offer(deal):
    """What the business sells, in generic words: the first sentence of its description with every identifier (name,
    website, owner) and web address taken out, at most about 100 characters; '' when nothing generic remains."""
    import re

    text = re.split(r'(?<=[.!?])\s', ' '.join((deal.description or '').split()), maxsplit=1)[0]
    text = re.sub(r'https?://\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|co|io|shop|store|test|example)\b\S*', ' ', text)
    for name in stock._names(deal):
        text = stock._pattern(name).sub(' ', text)
    text = ' '.join(re.sub(r'\s+([,.;:])', r'\1', text).split()).strip(' ,.;:-')
    if len(text) > 100:
        text = text[:100].rsplit(' ', 1)[0]
    return text if len(text.split()) >= 3 else ''


def _big_enough(width, height, slot):
    need = images.MIN_SIZE[images.slot_kind(slot)]
    return bool(width and height) and width >= need[0] and height >= need[1]


def _own_picture(deal, slot, used):
    for stored in StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                            cim_use__isnull=True, source_platform__in=DECLARED).order_by('created_at'):
        if stored.id in used:
            continue
        size = images.picture_size(stored)
        if size and _big_enough(size[0], size[1], slot):
            return stored, stored.source_platform
    return None, ''


def _save(deal, data, name):
    from api.views import save_upload

    return save_upload(deal, SimpleUploadedFile(name, data, content_type='image/jpeg'), 'image', None)


def _stock_picture(deal, slot, query):
    from dealhack.tasks import enqueue

    found = stock.search(deal, query, images.slot_kind(slot))
    taken = set(StoredFile.objects.filter(deal=deal, provenance__provider='unsplash').values_list('provenance__id', flat=True))
    for photo in found['results']:
        if photo['id'] in taken or not _big_enough(photo.get('width'), photo.get('height'), slot):
            continue
        data, provenance = stock.fetch(photo['id'])
        stored = _save(deal, data, f"unsplash-{photo['id']}.jpg")
        if getattr(stored, 'reused', False) and stored.cim_use:
            continue  # the same picture already shows elsewhere in the CIM
        stored.source_platform = 'unsplash'
        stored.license_name = stock.LICENCE
        stored.license_url = provenance['photoUrl'][:1000]
        stored.provenance = provenance
        stored.save(update_fields=['source_platform', 'license_name', 'license_url', 'provenance', 'updated_at'])
        job, created = create_job(kind=stock.DOWNLOAD_KIND, idempotency_key=f'unsplash-download:{stored.id}', deal=deal)
        if created:
            enqueue(job)
        return stored, 'unsplash'
    return None, ''


def can_generate():
    return 'openai' in settings.AI_PROVIDERS_ENABLED and bool(settings.OPENAI_API_KEY) and settings.CIM_GENERATE_PICTURES


def _generated_picture(deal, slot, subject, topic, job):
    cover = slot == 'cover'
    offer = _offer(deal)
    prompt = (f'A professional editorial photograph for an investment memorandum about a {subject} business'
              f'{" (" + offer + ")" if offer else ""}'
              f'{": " + topic if topic else ""}. Photorealistic, natural light, calm and premium composition with space '
              'for a text panel. No text, no letters, no logos, no brand names, no recognisable people.')
    data = generate_image(prompt, landscape=cover, deal=deal, job=job, task_type=GENERATE_KIND)
    stored = _save(deal, data, f'generated-{slot.replace(":", "-")}.jpg')
    if getattr(stored, 'reused', False) and stored.cim_use:
        raise ValueError('the generated image is the same as one already placed')
    stored.source_platform = 'generated'
    stored.license_name = 'AI-generated image'
    stored.provenance = {'provider': 'openai', 'model': settings.OPENAI_IMAGE_MODEL, 'prompt': prompt}
    stored.save(update_fields=['source_platform', 'license_name', 'provenance', 'updated_at'])
    return stored, 'generated'


def choose_pictures(deal, pages, job=None):
    """Fill the CIM's empty picture slots once per deal. Returns {slot: source} of the pictures placed."""
    own = StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                    source_platform__in=DECLARED).exists()
    if not settings.CIM_AUTO_PICTURES or not (own or stock.connected() or can_generate()):
        return {}
    marker, created = create_job(kind=KIND, idempotency_key=f'cim-pictures:{deal.id}', deal=deal)
    if not created:
        return {}
    filled = images.placed(deal, pages)
    taken = {'cover'} if filled['cover'] else set()
    taken |= {f"key:{pages[n - 1]['key']}" for n in filled['pages'] if pages[n - 1].get('key')}
    subject, placed, used = _subject(deal), {}, set()
    for slot in _slots(pages):
        if slot in taken:
            continue
        topic = TOPICS.get(slot[4:], '') if slot != 'cover' else ''
        stored, source = _own_picture(deal, slot, used)
        try:
            if stored is None and stock.connected():
                try:
                    stored, source = _stock_picture(deal, slot, f'{subject} {topic}'.strip())
                except stock.StockError as exc:  # a limit or an outage: an AI-generated image instead
                    logger.warning('Unsplash for %s of deal %s: %s', slot, deal.id, exc)
            if stored is None and can_generate():
                stored, source = _generated_picture(deal, slot, subject, topic, job)
            if stored is not None:
                images.set_placement(deal, stored, slot, source, stored.license_name or '', pages)
                used.add(stored.id)
                placed[slot] = source
        except (stock.StockError, AiBlocked, images.ImageError, ValueError, RuntimeError, OSError) as exc:
            logger.warning('CIM picture for %s of deal %s not placed: %s', slot, deal.id, exc)
        except Exception:  # noqa: BLE001 - an upload limit (ApiError) or anything else: this slot stays empty
            logger.exception('CIM picture for %s of deal %s not placed', slot, deal.id)
    Job.objects.filter(id=marker.id).update(status=Job.Status.SUCCEEDED, checkpoint={'placed': placed})
    return placed
