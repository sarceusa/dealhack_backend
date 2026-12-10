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
    data = read_json(request)
    before = cim_service.latest(deal)
    cim = call(cim_service.save_pages, deal, data.get('pages'), request.user, '', data.get('design'))
    if before is not None and cim.id == before.id:
        return deal_response(deal, notice=f'No changes since version {cim.number}; nothing to render again.')
    audit(request, 'cim.saved', deal, {'version': cim.number, 'design': cim.template_key})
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
    item = call(cim_service.request_revision, deal, data.get('instruction'), request.user, data.get('category'))
    audit(request, 'cim.revision_requested', deal, {'review_item': str(item.id), 'category': item.category})
    item.refresh_from_db()
    if item.status == 'rejected':  # an error keeps the request in the broker's queue, to send again later
        raise ApiError(f'Revision not applied: {cim_service.revision_error(item)}.', status=409)
    notice = 'Revision applied as a new version.' if item.status == 'fixed' else 'Revision request recorded.'
    return deal_response(deal, notice=notice)


@api_view('POST')
def cim_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    cim = call(cim_service.approve, deal, request.user, readiness_for(deal))
    audit(request, 'cim.approved', deal, {'version': cim.number})
    return deal_response(deal, notice=f'CIM version {cim.number} approved and locked. Listing content is next.')


@api_view('POST')
def cim_waive(request, deal_id, finding_id):
    deal = get_deal(request, deal_id)
    item = call(cim_service.waive_finding, deal, finding_id, read_json(request).get('reason'), request.user)
    audit(request, 'cim.finding_waived', deal, {'finding': str(item.id), 'reason': item.waiver_reason})
    return deal_response(deal, notice='Major finding waived. The reason is recorded with the approval history.')


@api_view('GET')
def cim_composition(request, deal_id):
    from collateral.composition import compose

    deal = get_deal(request, deal_id)
    plan = compose(deal)
    return JsonResponse({**plan, 'autodraftReady': cim_service.autodraft_ready(deal)})


@api_view('POST')
def cim_draft(request, deal_id):
    """Create the first CIM version from the composition now (the same draft the automatic job makes).

    With {"rebuild": true} it builds the next version from the current interview and approved financials, for a CIM
    whose inputs changed (e.g. an approved CIM made out of date by a new financial version). Earlier versions stay.
    """
    from collateral.composition import compose

    deal = get_deal(request, deal_id)
    if read_json(request).get('rebuild'):
        if not deal.cim_versions.exists():
            raise ApiError('There is no CIM to rebuild yet; start production instead', status=409)
        if not readiness_for(deal)['canStartCim']:
            raise ApiError('Rebuild needs the submitted Seller Interview and the approved financial review', status=409)
        pages = [{'title': p['title'], 'body': p['body']} for p in compose(deal)['pages']]
        cim = call(cim_service.save_pages, deal, pages, request.user, 'Rebuilt from current inputs')
        audit(request, 'cim.rebuilt', deal, {'version': cim.number, 'pages': len(pages)})
        return deal_response(deal, notice=f'Version {cim.number} rebuilt from the current interview and financials. Review it, then approve.')
    if deal.cim_versions.exists():
        raise ApiError('This deal already has CIM pages; edit them or request a revision instead', status=409)
    if not readiness_for(deal)['canStartCim']:
        raise ApiError('The CIM starts once the Seller Interview is submitted and the financial review is approved',
                       status=409)
    pages = [{'title': p['title'], 'body': p['body']} for p in compose(deal)['pages']]
    cim = call(cim_service.save_pages, deal, pages, request.user, 'Draft from the rule-based composition')
    audit(request, 'cim.drafted', deal, {'version': cim.number, 'pages': len(pages)})
    return deal_response(deal, notice=f'Version {cim.number} drafted with {len(pages)} pages. Edit every page before approval.')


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
    return JsonResponse({'number': cim.number, 'status': cim.status, 'design': cim_service.design_of(cim),
                         'createdAt': cim.created_at.isoformat(),
                         'pages': [{'title': p.get('title', ''), 'body': p.get('body', ''), 'renderFileId': p.get('render_file_id')}
                                   for p in cim.pages],
                         'pptxFileId': str(cim.pptx_file_id) if cim.pptx_file_id else None,
                         'pdfFileId': str(cim.pdf_file_id) if cim.pdf_file_id else None})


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
    page_count = len(latest.pages) if latest else 0
    try:
        cim_images.set_placement(deal, stored, data.get('use'), data.get('source'), data.get('license'), page_count)
    except cim_images.ImageError as exc:
        raise ApiError(str(exc), status=exc.status)
    use = stored.cim_use
    audit(request, 'cim.image_placed' if use else 'cim.image_removed', deal, {'file': str(stored.id), 'use': use or ''})
    where = 'the cover' if use == 'cover' else f'page {use[5:]}' if use else None
    notice = (f'Image set for {where}. Rebuild the CIM or save a new version to apply it.' if where
              else 'Image removed from the CIM. Rebuild or save a new version to apply it.')
    return deal_response(deal, notice=notice)
