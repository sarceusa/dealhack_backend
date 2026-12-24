"""Pictures the CIM picks by itself (D79, IMG-01/02): the cover and a few text pages get a picture when the broker has
not placed one, so a first CIM looks finished.

For each empty slot, in this order:
1. the client's own pictures on the deal whose source the broker has stated (company supplied, licensed, other);
2. on the cover, the industry page and the customers page only, a free Unsplash photo of the category (collateral.stock): never the
   company's name, website or owner (stock.search refuses those), its download reported as Unsplash requires, and
   captioned "Illustrative image" in the CIM;
3. there too, and only when the owner allows it (CIM_GENERATE_PICTURES), an AI-generated image from the business type,
   recorded with its cost; its source stays "AI-generated image".

A page about the company's products, people or operations never gets a stock or generated photo: a buyer would take it
for the company's own (D88). Without a company picture such a page is drawn as a table, a diagram or figures instead.
Each time the CIM is written it fills the slots still empty (D93), so a CIM written before a picture could be found gets
one on REGENERATE CIM. It never replaces a picture, never fills a slot it filled before (the broker took that picture off)
and never one the broker emptied (images.emptied_slots). A problem with one picture never stops the CIM; that slot simply
stays empty.

Before all that, when the broker has uploaded no pictures, website_pictures() takes the company's own from its website
(D91): its logo, a large picture on the cover, a product on the products page and, on the operations page, only a picture of
the work. They replace stock or generated pictures this module placed, never one the broker chose. A site that could not be
read is read again by the next CIM (D93).
"""
import logging
import re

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
MAX_PAGE_PICTURES = 4
# Pages that take a picture (drawn as a photo beside cards, D85), in the order they get one, with what the picture shows.
# The first three show the company itself, so only its own pictures; the industry page may show the category.
TOPICS = {'products-services': 'products', 'operations-team': 'team at work', 'customers-market': 'customers',
          'industry-market': ''}
# The slots a stock or generated photo may fill: they show the category or its customers, never the company (D88, D93).
ILLUSTRATIVE = ('cover', 'key:industry-market', 'key:customers-market')


def _slots(pages):
    """['cover', 'key:<key>' ...]: the cover, then up to MAX_PAGE_PICTURES text pages that can show a picture (not the
    Executive Summary beside its snapshot, nor numbered points)."""
    keys = [p['key'] for p in pages if p.get('key') in TOPICS and (p.get('layout') or 'text') == 'text'
            and not p.get('points') and not p.get('snapshot')]
    keys += [p['key'] for p in pages if p.get('key') == 'industry-market' and p['key'] not in keys]
    keys.sort(key=list(TOPICS).index)
    return ['cover'] + [f'key:{key}' for key in keys[:MAX_PAGE_PICTURES]]


SELLS = re.compile(r'\b(?:sell|sells|selling|makes?|making|produces?|producing|offers?|offering|provides?|providing|'
                   r'manufactures?|manufacturing|designs?|designing)\s+(.+?)(?:\s+(?:and|to|for|through|via|directly|'
                   r'online|in|across|with|from|at|by|on)\b|[,.;]|$)', re.I)
PRONOUNS = ('them', 'it', 'its', 'their', 'our', 'his', 'her', 'these', 'those', 'this')


# Business types that say nothing a photo can show: "e-commerce customers" found a card reader for an oatmeal brand (D103).
GENERIC = {'', 'other', 'e-commerce', 'ecommerce', 'e commerce', 'online store', 'online shop', 'online retail', 'retail',
           'service', 'services', 'small business', 'business'}
# The CIM pages whose words may say what the business sells, when its description does not.
OFFER_PAGES = ('executive-summary', 'products-services')


def _subject(deal, pages=()):
    """What the business sells in generic words ("hand-poured soy candles", from the description with every identifier
    taken out, else from the CIM's opening and products pages), for searches and prompts; its business type when none of
    them says (a search for "e-commerce products" found a papaya and make-up for a candle maker); '' when that type is
    generic."""
    texts = [_offer(deal)] + [_generic(deal, sentence) for page in pages or () if page.get('key') in OFFER_PAGES
                              for field in ('lede', 'headline', 'body') for sentence in _sentences(page.get(field))]
    for text in texts:
        for match in SELLS.finditer(text or ''):
            words = match.group(1).split()
            if 2 <= len(words) <= 5 and words[0].lower() not in PRONOUNS:
                return ' '.join(words).lower()
    words = stock.suggested_query(deal)
    return '' if words in GENERIC else words


def _sentences(text):
    import re

    return [s for s in re.split(r'(?<=[.!?])\s', ' '.join(str(text or '').split())) if s]


def _offer(deal):
    """What the business sells, in generic words: the first sentence of its description with every identifier (name,
    website, owner) and web address taken out, at most about 100 characters; '' when nothing generic remains."""
    return _generic(deal, (_sentences(deal.description) or [''])[0])


def _generic(deal, text):
    """`text` with every identifier of the deal (name, website, owner) and web address taken out, at most about 100
    characters; '' when fewer than three words remain."""
    import re

    text = re.sub(r'https?://\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|co|io|shop|store|test|example)\b\S*', ' ', text)
    for name in stock._names(deal):
        text = stock._pattern(name).sub(' ', text)
    text = ' '.join(re.sub(r'\s+([,.;:])', r'\1', text).split()).strip(' ,.;:-')
    if len(text) > 100:
        text = text[:100].rsplit(' ', 1)[0]
    return text if len(text.split()) >= 3 else ''


def _big_enough(width, height, slot):
    need = images.MIN_SIZE[images.slot_kind(slot)]
    return bool(width and height) and width >= need[0] and height >= need[1] and images.sharp_enough((width, height), slot)


def _own_picture(deal, slot, used):
    used_files = list(StoredFile.objects.filter(id__in=used))
    for stored in StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                            cim_use__isnull=True, source_platform__in=DECLARED).order_by('created_at'):
        if stored.id in used:
            continue
        size = images.picture_size(stored)
        if size and _big_enough(size[0], size[1], slot) and not images.looks_like(stored, used_files):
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
    offer = _offer(deal)
    prompt = (f'A professional editorial photograph for an investment memorandum about a {subject} business'
              f'{" (" + offer + ")" if offer else ""}'
              f'{": " + topic if topic else ""}. Photorealistic, natural light, calm and premium composition with space '
              'and nothing that names a company. No text, no letters, no logos, no brand names, no recognisable people.')
    data = generate_image(prompt, landscape=False, deal=deal, job=job, task_type=GENERATE_KIND)
    stored = _save(deal, data, f'generated-{slot.replace(":", "-")}.jpg')
    if getattr(stored, 'reused', False) and stored.cim_use:
        raise ValueError('the generated image is the same as one already placed')
    stored.source_platform = 'generated'
    stored.license_name = 'AI-generated image'
    stored.provenance = {'provider': 'openai', 'model': settings.OPENAI_IMAGE_MODEL, 'prompt': prompt}
    stored.save(update_fields=['source_platform', 'license_name', 'provenance', 'updated_at'])
    return stored, 'generated'


SITE = 'company_website'
WORK = re.compile(r'kitchen|workshop|facilit|factory|plant|production|warehouse|team|pour|bakery|making|manufactur|line\b|craft', re.I)
PRODUCT = re.compile(r'/products?/|/collections?/|/shop\b|product', re.I)
MOST_SITE_PICTURES = 10
SITE_SLOTS = (('logo', 200), ('cover', 1400), ('key:products-services', 800), ('key:operations-team', 800))


def site_rank(p):
    """The order the company's pictures are taken in: the logo first (the one in the page header before any other), then
    shared, product and work pictures."""
    return (not p['logo'], not p.get('header'), not p['shared'], not PRODUCT.search(p['url'] + p['page']),
            not WORK.search(f"{p['alt']} {p['url']} {p['page']}"))


def _site_files(deal, found):
    """The company's pictures downloaded and stored with their provenance: the logo first, then shared, product and work pictures."""
    from django.utils import timezone

    from deals import website

    stored = []
    for picture in sorted(found, key=site_rank)[:MOST_SITE_PICTURES]:
        try:
            data = website.fetch_picture(picture['url'])
            name = picture['url'].split('?')[0].rsplit('/', 1)[-1][:80] or 'picture'
            if not re.search(r'\.(?:jpe?g|png|webp)$', name, re.I):
                name += '.png' if data[:4] == b'\x89PNG' else '.jpg'
            item = _save(deal, data, f'website-{name}')
        except Exception as exc:  # noqa: BLE001 - one picture that cannot be read or stored is left out
            logger.info('Website picture %s of deal %s left out: %s', picture['url'], deal.id, exc)
            continue
        if item.source_platform not in ('', None, SITE):
            continue  # the same picture is already on the deal from another source
        item.source_platform, item.license_name, item.license_url = SITE, "The company's own website", picture['page'][:1000]
        item.provenance = {'provider': SITE, 'page': picture['page'], 'picture': picture['url'], 'alt': picture['alt'], 'logo': picture['logo'],
                           'shared': picture['shared'], 'at': timezone.now().isoformat()}
        item.save(update_fields=['source_platform', 'license_name', 'license_url', 'provenance', 'updated_at'])
        stored.append(item)
    return stored


def site_picture(deal, logo=True):
    """The company's own logo (or, with logo=False, its best other picture) from its website, for a revision request that asks
    for it (D107). The site's pictures are read now when none is stored yet; None when the site has none."""
    from deals import website

    def stored():
        return [s for s in StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                                     source_platform=SITE).order_by('created_at')
                if bool((s.provenance or {}).get('logo')) == logo]
    found = stored()
    if not found and (deal.website or '').strip():
        _site_files(deal, website.site_pictures(deal.website)['pictures'])
        found = stored()
    return found[0] if found else None


def _fits(stored, slot):
    """Whether one of the company's pictures suits a place: only the logo is the logo, a product page shows products, the operations
    page shows the work."""
    p = stored.provenance or {}
    words = f"{p.get('alt', '')} {p.get('picture', '')} {p.get('page', '')}"
    if slot == 'logo':
        return bool(p.get('logo'))
    if p.get('logo'):
        return False
    if slot == 'key:products-services':
        return bool(PRODUCT.search(words))
    if slot == 'key:operations-team':
        return bool(WORK.search(words))
    return True


def website_pictures(deal, pages):
    """{slot: file id} of the company's own pictures placed from its website, when the broker has uploaded none. The site is read
    once per website address (again when it could not be read); a place the broker emptied or filled is left as the broker left it."""
    from deals import website

    live = StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True)
    if not getattr(settings, 'CIM_WEBSITE_PICTURES', False) or not (deal.website or '').strip() or live.filter(source_platform__in=DECLARED).exists():
        return {}
    record = images.research_of(deal)
    site = dict(record.get('pictures') or {})
    if site.get('site') != deal.website or site.get('error'):
        found = website.site_pictures(deal.website)
        _site_files(deal, found['pictures'])
        site = {'site': deal.website, 'error': found['error'], 'placed': dict(site.get('placed') or {}) if site.get('site') == deal.website else {}}
    emptied = set(record.get(images.EMPTIED) or [])
    mine = Job.objects.filter(idempotency_key=f'cim-pictures:{deal.id}').values_list('checkpoint', flat=True).first() or {}
    automatic = set((mine.get('placed') or {}) if isinstance(mine, dict) else {})
    keys = {p.get('key') for p in pages}
    taken = {s.cim_use: s for s in live.exclude(cim_use__isnull=True)}
    candidates = list(live.filter(source_platform=SITE).order_by('created_at'))
    used = [s for s in candidates if s.cim_use]
    placed = {}
    for slot, least in SITE_SLOTS:
        if slot.startswith('key:') and slot[4:] not in keys or slot in site['placed'] or slot in emptied:
            continue
        current = taken.get(slot)
        if current is not None and not (current.source_platform in ('unsplash', 'generated') and slot in automatic):
            continue
        for stored in candidates:
            size = images.picture_size(stored)
            if stored.cim_use or not size or size[0] < least or not _fits(stored, slot) or images.looks_like(stored, used):
                continue
            try:
                images.set_placement(deal, stored, slot, SITE, stored.license_name, pages)
            except images.ImageError:
                continue
            used.append(stored)
            placed[slot] = site['placed'][slot] = str(stored.id)
            break
    record['pictures'] = site
    type(deal).objects.filter(id=deal.id).update(auto_research=record)
    deal.auto_research = record
    return placed


def choose_pictures(deal, pages, job=None):
    """Fill the CIM's picture slots that are still empty, each time the CIM is written. Returns {slot: source} of the pictures
    placed."""
    own = StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
                                    source_platform__in=DECLARED).exists()
    if not settings.CIM_AUTO_PICTURES or not (own or stock.connected() or can_generate()):
        return {}
    marker, _created = create_job(kind=KIND, idempotency_key=f'cim-pictures:{deal.id}', deal=deal)
    before = (marker.checkpoint or {}).get('placed') if isinstance(marker.checkpoint, dict) else None
    before = dict(before or {})  # the slots filled before: one now empty was emptied by the broker
    emptied = set(images.research_of(deal).get(images.EMPTIED) or [])
    filled = images.placed(deal, pages)
    taken = {'cover'} if filled['cover'] else set()
    taken |= {f"key:{pages[n - 1]['key']}" for n in filled['pages'] if pages[n - 1].get('key')}
    subject, placed, used = _subject(deal, pages), {}, set()
    # the cover may show the category even when only a generic type is known; a page shows nothing rather than an unrelated photo
    fallback = subject or stock.suggested_query(deal)
    cover_subject = fallback if fallback not in ('', 'other') else 'small business'
    for slot in _slots(pages):
        if slot in taken or slot in before or slot in emptied:
            continue
        topic = TOPICS.get(slot[4:], '') if slot != 'cover' else ''
        stored, source = _own_picture(deal, slot, used)
        try:
            if stored is None and (slot not in ILLUSTRATIVE or slot != 'cover' and not subject):
                continue
            if stored is None and stock.connected():
                try:
                    stored, source = _stock_picture(deal, slot, f'{subject if slot != "cover" else cover_subject} {topic}'.strip())
                except stock.StockError as exc:  # a limit or an outage: an AI-generated image instead
                    logger.warning('Unsplash for %s of deal %s: %s', slot, deal.id, exc)
            if stored is None and can_generate():
                stored, source = _generated_picture(deal, slot, subject if slot != 'cover' else cover_subject, topic, job)
            if stored is not None:
                images.set_placement(deal, stored, slot, source, stored.license_name or '', pages)
                used.add(stored.id)
                placed[slot] = source
        except (stock.StockError, AiBlocked, images.ImageError, ValueError, RuntimeError, OSError) as exc:
            logger.warning('CIM picture for %s of deal %s not placed: %s', slot, deal.id, exc)
        except Exception:  # noqa: BLE001 - an upload limit (ApiError) or anything else: this slot stays empty
            logger.exception('CIM picture for %s of deal %s not placed', slot, deal.id)
    Job.objects.filter(id=marker.id).update(status=Job.Status.SUCCEEDED, checkpoint={'placed': {**before, **placed}})
    return placed
