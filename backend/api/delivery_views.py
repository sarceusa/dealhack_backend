"""Buyer Q&A pack and the completion bundle."""
from django.http import HttpResponse, JsonResponse

from collateral import delivery, qa
from operations.email import friendly_error

from .views import ApiError, api_view, audit, get_deal, read_json


def qa_payload(deal, status=200, **extra):
    return JsonResponse({'qa': qa.serialize(deal), **extra}, status=status)


@api_view('GET', 'PATCH')
def qa_pack(request, deal_id):
    deal = get_deal(request, deal_id)
    if request.method == 'GET':
        return qa_payload(deal)
    try:
        pack = qa.save(deal, read_json(request))
    except qa.QaError as exc:
        raise ApiError(str(exc), status=exc.status)
    audit(request, 'qa.saved', deal, {'version': pack.number, 'items': len(pack.items)})
    return qa_payload(deal, notice='Buyer Q&A saved.')


@api_view('POST')
def qa_draft(request, deal_id):
    """Draft answers with AI: fills only the empty answers, from the approved CIM (collateral.qa_writer)."""
    from collateral import qa_writer
    from operations.ai import quick_calls

    deal = get_deal(request, deal_id)
    try:
        with quick_calls():  # inside the request: one try per model, no waiting out a rate limit
            result = qa_writer.draft(deal)
    except qa.QaError as exc:
        raise ApiError(str(exc), status=exc.status)
    drafted, empty = result['drafted'], result['empty']
    audit(request, 'qa.ai_drafted', deal, {'version': result['pack'].number if result['pack'] else 0,
                                           'drafted': drafted, 'leftEmpty': empty})
    if not drafted:
        return qa_payload(deal, notice='The approved CIM does not answer these questions. Their answers are still empty.')
    notice = (f'The AI drafted {drafted} answer{"s" if drafted != 1 else ""}. Fact-check each one before approval.'
              + (f' {empty} question{"s" if empty != 1 else ""} could not be answered from the approved CIM.' if empty else '')
              + (f' {result["problem"]}' if result['problem'] else ''))
    return qa_payload(deal, notice=notice)


@api_view('POST')
def qa_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    try:
        pack = qa.approve(deal, request.user)
    except qa.QaError as exc:
        return JsonResponse({'error': str(exc), **exc.extra}, status=exc.status)
    audit(request, 'qa.approved', deal, {'version': pack.number})
    return qa_payload(deal, notice=f'Buyer Q&A version {pack.number} approved and locked.')


@api_view('GET')
def delivery_status(request, deal_id):
    deal = get_deal(request, deal_id)
    emails = [{'kind': e.kind, 'to': e.recipients, 'subject': e.subject, 'status': e.status, 'attempts': e.attempts,
               'createdAt': e.created_at.isoformat(), 'error': friendly_error(e.error)}
              for e in deal.emails.order_by('-created_at')[:30]]
    return JsonResponse({**delivery.slots(deal), 'emails': emails})


@api_view('GET')
def bundle_zip(request, deal_id):
    deal = get_deal(request, deal_id)
    try:
        content, manifest = delivery.build_zip(deal)
    except delivery.DeliveryError as exc:
        raise ApiError(str(exc), status=exc.status)
    audit(request, 'delivery.bundle_downloaded', deal, {'cim': manifest['cimVersion'], 'listing': manifest['listingVersion'],
                                                        'files': len(manifest['files'])})
    response = HttpResponse(content, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{deal.code}_Completion_Bundle.zip"'
    return response
