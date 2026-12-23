"""Step 3: CIM pages, revisions and approval."""
from django.http import JsonResponse

from collateral import cim as cim_service

from .financial_views import readiness_for
from .interview_views import deal_response
from .views import ApiError, api_view, audit, get_deal, read_json


def call(func, *args):
    try:
        return func(*args)
    except cim_service.CimError as exc:
        raise ApiError(str(exc), status=exc.status)


@api_view('PATCH')
def cim_save(request, deal_id):
    deal = get_deal(request, deal_id)
    data = read_json(request)  # a 'design' sent by an older page is ignored: the brand's colours apply
    before = cim_service.latest(deal)
    cim = call(cim_service.save_pages, deal, data.get('pages'), request.user, '')
    if before is not None and cim.id == before.id:
        return deal_response(deal, notice=f'No changes since version {cim.number}; nothing to render again.')
    audit(request, 'cim.saved', deal, {'version': cim.number})
    state = cim_service.render_state(cim)
    if cim.status == 'ready':
        notice = f'Version {cim.number} saved, rendered to PDF and checked.'
    elif state['status'] == 'blocked':
        notice = f"Version {cim.number} saved as PowerPoint. PDF rendering is blocked: {state['error']}"
    else:
        notice = f'Version {cim.number} saved. Rendering is in progress.'
    return deal_response(deal, notice=notice)


@api_view('POST')
def cim_revision(request, deal_id):
    deal = get_deal(request, deal_id)
    data = read_json(request)
    # {"page": n} revises that page, {"page": null} the whole CIM; with no page field, "page N" in the text picks it.
    item = call(cim_service.request_revision, deal, data.get('instruction'), request.user, data.get('category'),
                data.get('page'), 'page' not in data, data.get('scope') or None)
    audit(request, 'cim.revision_requested', deal, {'review_item': str(item.id), 'category': item.category,
                                                    'scope': item.scope, 'page': item.page_number})
    item.refresh_from_db()
    if item.status == 'rejected':  # an error keeps the request in the broker's queue, to send again later
        raise ApiError(f'Revision not applied: {cim_service.revision_error(item)}.', status=409)
    notice = cim_service.revision_notice(item) if item.status == 'fixed' else 'Revision request recorded.'
    return deal_response(deal, notice=notice)


@api_view('POST')
def cim_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    cim = call(cim_service.approve, deal, request.user, readiness_for(deal))
    audit(request, 'cim.approved', deal, {'version': cim.number})
    notice = f'CIM version {cim.number} approved and locked. Listing content is next.'
    job = _start_listing_draft(deal)
    if job is not None:
        from collateral.listing_writer import writer_state

        state = writer_state(deal)['state']
        if state == 'done':
            notice += ' The AI wrote a listing draft from it: review it in Step 4.'
        elif state in ('queued', 'running'):
            notice += ' The AI is writing the listing draft (Step 4).'
    return deal_response(deal, notice=notice)


def _start_listing_draft(deal):
    """The first listing draft, written by the AI once the CIM is approved (collateral.listing_writer.autostart).
    Approval never depends on it: any error is logged and Step 4 stays available to write by hand."""
    import logging

    from django.db import transaction

    from collateral.listing_writer import autostart

    try:
        with transaction.atomic():
            return autostart(deal)
    except Exception:  # noqa: BLE001 - the approval stands; the writer's own failures are recorded on its job
        logging.getLogger(__name__).exception('The automatic listing draft could not be started for deal %s', deal.id)
        return None


@api_view('POST')
def cim_waive(request, deal_id, finding_id):
    deal = get_deal(request, deal_id)
    item = call(cim_service.waive_finding, deal, finding_id, read_json(request).get('reason'), request.user)
    audit(request, 'cim.finding_waived', deal, {'finding': str(item.id), 'reason': item.waiver_reason})
    return deal_response(deal, notice='Major finding waived. The reason is recorded with the approval history.')


@api_view('POST')
def cim_restore(request, deal_id, number):
    """Bring back an earlier version's pages as a new version (every version stays; the new one needs its own approval)."""
    from collateral import writer

    deal = get_deal(request, deal_id)
    if writer.writing(deal):
        raise ApiError('The CIM is being written. Wait until it finishes, then restore.', status=409)
    cim = call(cim_service.restore, deal, number, request.user)
    audit(request, 'cim.restored', deal, {'from': number, 'version': cim.number})
    return deal_response(deal, notice=f'Version {number} restored as version {cim.number}. Review it, then approve.')


@api_view('GET')
def cim_composition(request, deal_id):
    from collateral.composition import compose

    deal = get_deal(request, deal_id)
    plan = compose(deal)
    pages = [{k: v for k, v in page.items() if k != 'answers'} for page in plan['pages']]  # the writer's inputs stay inside
    return JsonResponse({**plan, 'pages': pages, 'autodraftReady': cim_service.autodraft_ready(deal)})


@api_view('POST')
def cim_draft(request, deal_id):
    """Write the first CIM version now (the same run the automatic draft makes): the AI writer writes the narrative
    pages from the current interview, verified research and approved financials (collateral.writer), then the version
    is saved and rendered. The writing runs in the background where the server allows it; the CIM page shows progress.

    With {"rebuild": true} it writes the next version from the current inputs, for a CIM whose inputs changed (e.g. an
    approved CIM made out of date by a new financial version). Earlier versions stay.
    """
    from collateral import writer

    deal = get_deal(request, deal_id)
    rebuild = bool(read_json(request).get('rebuild'))
    if writer.writing(deal):
        raise ApiError('The CIM is being written. Wait until it finishes (this page updates by itself).', status=409)
    if rebuild:
        if not deal.cim_versions.exists():
            raise ApiError('There is no CIM to rebuild yet; start production instead', status=409)
        if not readiness_for(deal)['canStartCim']:
            raise ApiError('Rebuild needs the submitted Seller Interview and the approved financial review', status=409)
    else:
        if deal.cim_versions.exists():
            raise ApiError('This deal already has CIM pages; edit them or request a revision instead', status=409)
        if not readiness_for(deal)['canStartCim']:
            raise ApiError('The CIM starts once the Seller Interview is submitted and the financial review is approved',
                           status=409)
    before = cim_service.latest(deal)
    job = call(writer.start, deal, 'Rebuilt from current inputs' if rebuild else 'Written by the AI writer')
    cim = cim_service.latest(deal)
    if job.status == 'succeeded' and cim is not None and (before is None or cim.id != before.id):
        audit(request, 'cim.rebuilt' if rebuild else 'cim.drafted', deal, {'version': cim.number, 'pages': len(cim.pages)})
        notice = (f'Version {cim.number} rebuilt from the current interview and financials. Review it, then approve.'
                  if rebuild else f'Version {cim.number} written with {len(cim.pages)} pages. Review every page before approval.')
    elif job.status == 'succeeded':
        notice = f'No changes since version {cim.number}: the current inputs give the same pages.'
    elif job.status == 'failed' and job.error:
        raise ApiError(f'The CIM could not be written: {job.error}', status=409)
    elif job.error:  # an unexpected error: the job is tried again later
        raise ApiError('The CIM could not be written right now. It will be tried again in a few minutes.', status=409)
    else:
        audit(request, 'cim.writing_started', deal, {'job': str(job.id), 'rebuild': rebuild})
        notice = 'The AI writer is writing the CIM. This page shows its progress and updates by itself.'
    return deal_response(deal, notice=notice)


@api_view('GET')
def cim_outline(request, deal_id):
    from django.http import HttpResponse

    from collateral.composition import outline_text

    deal = get_deal(request, deal_id)
    response = HttpResponse(outline_text(deal, cim_service.latest(deal)), content_type='text/plain; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{deal.code}_CIM_outline.txt"'
    return response


@api_view('GET')
def cim_version(request, deal_id, number):
    deal = get_deal(request, deal_id)
    cim = deal.cim_versions.filter(number=number).first()
    if cim is None:
        raise ApiError('CIM version not found', status=404)
    from .serializers import serialize_cim_page

    return JsonResponse({'number': cim.number, 'status': cim.status, 'createdAt': cim.created_at.isoformat(),
                         'pages': [serialize_cim_page(p) for p in cim.pages],
                         'pptxFileId': str(cim.pptx_file_id) if cim.pptx_file_id else None,
                         'pdfFileId': str(cim.pdf_file_id) if cim.pdf_file_id else None})


@api_view('POST')
def cim_financials(request, deal_id):
    """Redraw only the financial pages (and the opening page's key figures) from the approved financial review, as a new version."""
    from collateral import writer

    deal = get_deal(request, deal_id)
    if writer.writing(deal):
        raise ApiError('The CIM is being written. Wait until it finishes, then update the financial pages.', status=409)
    before = cim_service.latest(deal)
    cim, changed = call(cim_service.update_financials, deal, request.user)
    if before is not None and cim.id == before.id:
        return deal_response(deal, notice=f'The financial pages already show the approved figures (version {cim.number}).')
    audit(request, 'cim.financials_updated', deal, {'version': cim.number, 'pages': changed})
    return deal_response(deal, notice=f"Version {cim.number} has the approved figures. Updated: {', '.join(changed)}. The text of the other pages did not change; the review flags any figure in it that no longer agrees.")


@api_view('POST')
def cim_retry_render(request, deal_id):
    deal = get_deal(request, deal_id)
    cim, job = call(cim_service.retry_render, deal)
    audit(request, 'cim.render_retried', deal, {'version': cim.number, 'job': str(job.id)})
    state = cim_service.render_state(cim)
    notice = (f'Version {cim.number} rendered.' if job.status == 'succeeded' else
              f"Rendering is still {state['status']}: {state['error']}" if state['status'] in ('blocked', 'failed') else
              'Rendering again.')
    return deal_response(deal, notice=notice)


@api_view('GET', 'POST')
def stock_images(request, deal_id):
    """Free stock photos from Unsplash (IMG-01, D52). GET: whether search is connected and a suggested query; with
    ?q= and slot=cover|page, the results. POST {photoId}: add the photo to the deal's pictures."""
    deal = get_deal(request, deal_id)
    return stock_add(request, deal) if request.method == 'POST' else stock_search(request, deal)


def stock_search(request, deal):
    from collateral import stock

    base = {'connected': stock.connected(), 'unsplashUrl': stock.utm(stock.UNSPLASH_HOME)}
    query = request.GET.get('q')
    if query is None:
        return JsonResponse({**base, 'suggested': stock.suggested_query(deal)})
    try:
        found = stock.search(deal, query, request.GET.get('slot') or 'page')
    except stock.StockError as exc:
        raise ApiError(str(exc), status=exc.status)
    return JsonResponse({**base, **found})


def stock_add(request, deal):
    """Store the chosen photo like an uploaded picture (metadata stripped), with private provenance; a job triggers
    Unsplash's download endpoint. The same photo added again returns the file already on the deal."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from collateral import stock
    from dealhack.services.jobs import create_job
    from dealhack.tasks import enqueue
    from deals.models import StoredFile

    from .views import save_upload

    photo_id = str(read_json(request).get('photoId') or '')
    live = StoredFile.objects.filter(deal=deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True)
    if photo_id and live.filter(provenance__provider='unsplash', provenance__id=photo_id).exists():
        return deal_response(deal, notice='This photo is already on the deal.')
    try:
        data, provenance = stock.fetch(photo_id)
    except stock.StockError as exc:
        raise ApiError(str(exc), status=exc.status)
    upload = SimpleUploadedFile(f'unsplash-{photo_id}.jpg', data, content_type='image/jpeg')
    stored = save_upload(deal, upload, 'image', request.user)
    if getattr(stored, 'reused', False):
        return deal_response(deal, notice='This picture is already on the deal.')
    stored.source_platform = 'unsplash'
    stored.license_name = stock.LICENCE
    stored.license_url = provenance['photoUrl'][:1000]
    stored.provenance = provenance
    stored.save(update_fields=['source_platform', 'license_name', 'license_url', 'provenance', 'updated_at'])
    audit(request, 'cim.stock_image_added', deal, {'file': str(stored.id), 'photo': photo_id})
    job, created = create_job(kind=stock.DOWNLOAD_KIND, idempotency_key=f'unsplash-download:{stored.id}', deal=deal)
    if created:
        enqueue(job)
    return deal_response(deal, notice='Photo added. Choose where it appears below.')


@api_view('PATCH')
def cim_image(request, deal_id, file_id):
    """Place an uploaded image on the CIM cover or a page, with its provenance (IMG-01/02)."""
    from collateral import images as cim_images
    from deals.models import StoredFile

    deal = get_deal(request, deal_id)
    stored = StoredFile.objects.filter(deal=deal, id=file_id, deleted_at__isnull=True).first()
    if stored is None:
        raise ApiError('Image not found', status=404)
    data = read_json(request)
    latest = cim_service.latest(deal)
    pages = list(latest.pages) if latest else []
    try:
        if data.get('focus') and stored.category == StoredFile.Category.IMAGE:  # what stays in view when it is cropped
            cim_images.set_focus(stored, str(data['focus']))
        cim_images.set_placement(deal, stored, data.get('use'), data.get('source'), data.get('license'), pages)
    except cim_images.ImageError as exc:
        raise ApiError(str(exc), status=exc.status)
    use = stored.cim_use
    audit(request, 'cim.image_placed' if use else 'cim.image_removed', deal, {'file': str(stored.id), 'use': use or ''})
    where = cim_images.use_label(use, pages) if use else None
    notice = (f'Image set for {where}. Rebuild the CIM or save a new version to apply it.' if where
              else 'Image removed from the CIM. Rebuild or save a new version to apply it.')
    return deal_response(deal, notice=notice)
