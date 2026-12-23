"""Research & context, the pre-CIM completeness score and interview follow-ups."""
from django.http import JsonResponse

from deals import completeness, research

from .views import ApiError, api_view, audit, get_deal, read_json


def payload(deal, **extra):
    deal.refresh_from_db()
    return JsonResponse({'research': research.summary(deal), 'completeness': completeness.score(deal),
                         'followups': completeness.followup_candidates(deal), 'topics': research.TOPICS,
                         'files': [{'_id': str(f.id), 'name': f.original_name} for f in
                                   deal.files.filter(deleted_at__isnull=True, storage_key__isnull=False).order_by('created_at')],
                         **extra})


def call(func, *args):
    try:
        return func(*args)
    except research.ResearchError as exc:
        raise ApiError(str(exc), status=exc.status)
    except ValueError as exc:
        raise ApiError(str(exc))


@api_view('GET', 'POST')
def research_list(request, deal_id):
    deal = get_deal(request, deal_id)
    if request.method == 'GET':
        return payload(deal)
    item = call(research.add_finding, deal, read_json(request), request.user)
    audit(request, 'research.added', deal, {'topic': item.topic, 'source': item.source_url or str(item.source_file_id)})
    return payload(deal, notice='Research finding added.')


@api_view('PATCH', 'DELETE')
def research_item(request, deal_id, item_id):
    deal = get_deal(request, deal_id)
    if request.method == 'DELETE':
        call(research.delete_finding, deal, item_id)
        audit(request, 'research.deleted', deal, {'item': str(item_id)})
        return payload(deal, notice='Finding removed.')
    verified = bool(read_json(request).get('verified'))
    call(research.set_verified, deal, item_id, verified, request.user)
    audit(request, 'research.verified' if verified else 'research.unverified', deal, {'item': str(item_id)})
    return payload(deal, notice='Marked as verified by broker.' if verified else 'Verification removed.')


@api_view('POST')
def research_market(request, deal_id):
    """Look for published figures the market page can compare. They arrive unverified, like all research."""
    from deals.auto_research import start_comparables

    deal = get_deal(request, deal_id)
    call(start_comparables, deal)
    audit(request, 'research.market_search', deal, {})
    return payload(deal, notice='Searching for comparable market figures. This takes a minute or two.')


@api_view('POST')
def research_review(request, deal_id):
    deal = get_deal(request, deal_id)
    research.mark_reviewed(deal, request.user)
    audit(request, 'research.reviewed', deal, {'hash': deal.research_reviewed_hash})
    return payload(deal, notice='Research reviewed.')


@api_view('POST')
def interview_followups(request, deal_id):
    deal = get_deal(request, deal_id)
    added = call(completeness.add_followups, deal, read_json(request).get('ids'), request.user)
    audit(request, 'interview.followups_added', deal, {'count': added})
    note = (f'{added} follow-up question(s) added to the interview. Approve it and send it to the seller again.'
            if added else 'Those follow-ups are already in the interview.')
    return payload(deal, notice=note)
