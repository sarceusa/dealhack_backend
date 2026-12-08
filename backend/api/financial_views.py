"""Financial figures, the financial review (approve / resolve conflicts) and the readiness gate for CIM production."""
from django.http import JsonResponse

from collateral.relaunch import open_reopen_items
from deals import financials
from interviews.models import Interview
from interviews.services import progress

from .interview_views import deal_response
from .views import ApiError, api_view, audit, get_deal, read_json

SETTING_KEYS = ('addbacks', 'currency', 'fxRate', 'fxAsOf', 'fxSource', 'newerBusiness', 'newerBusinessNote')

def readiness_for(deal):
    interview = deal.interviews.order_by('-created_at').first()
    complete, total = progress(interview) if interview else (0, 0)
    interview_ready = bool(interview) and interview.status == Interview.Status.SUBMITTED
    financial = financials.financial_status(deal)
    reopened = open_reopen_items(deal.launches.order_by('-number').first())
    return {
        'interviewReady': interview_ready,
        'interviewStatus': interview.status if interview else 'missing',
        'interviewProgress': {'complete': complete, 'total': total},
        'financialReady': financial['ready'],
        'financial': financial,
        'reopened': reopened,
        'canStartCim': interview_ready and financial['ready'] and not reopened,
    }


def call(func, *args):
    try:
        return func(*args)
    except financials.FinancialError as exc:
        raise ApiError(str(exc))


@api_view('GET')
def readiness(request, deal_id):
    return JsonResponse(readiness_for(get_deal(request, deal_id)))


@api_view('PATCH')
def financials_save(request, deal_id):
    deal = get_deal(request, deal_id)
    data = read_json(request)
    extra = {k: data[k] for k in SETTING_KEYS if k in data}
    try:
        review, reasons = financials.save_rows(deal, data.get('financials'), user=request.user, extra=extra)
    except financials.FinancialError as exc:
        raise ApiError(str(exc))
    audit(request, 'financials.saved', deal, {'version': review.version, 'status': review.status})
    status = financials.financial_status(deal)
    if status['status'] == 'ready':
        notice = f'Financial version {review.version} saved and ready for approval.'
    else:
        notice = f"Financial version {review.version} saved ({status['label']}). Resolve the items listed before approving."
    return deal_response(deal, notice=notice, financial=status)


@api_view('POST')
def financials_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    acknowledged = bool(read_json(request).get('acknowledgeNewer'))
    review = call(financials.approve, deal, request.user, acknowledged)
    from collateral.cim import queue_autodraft

    auto = queue_autodraft(deal)
    audit(request, 'financials.approved', deal, {'version': review.version, 'hash': review.approved_hash,
                                                 **({'newerBusinessAcknowledged': True} if review.newer_business else {})})
    return deal_response(deal, notice=f'Financial version {review.version} approved. ' + (
                         'The first CIM draft was queued from the page composition.' if auto else 'CIM production can use it.'),
                         financial=financials.financial_status(deal))


@api_view('POST')
def financials_require_review(request, deal_id):
    """Send an approved financial version back for review (a new unapproved copy); the CIM built on it goes stale."""
    deal = get_deal(request, deal_id)
    reason = str(read_json(request).get('reason') or '').strip()
    if len(reason) < 5:
        raise ApiError('Say why the financials need another review')
    current = financials.current_review(deal)
    if current is None or not current.approved_at:
        raise ApiError('The current financial version is not approved, so it already needs review', status=409)
    review = financials.reopen_for_review(deal, request.user)
    audit(request, 'financials.review_required', deal, {'from': current.version, 'version': review.version,
                                                        'reason': reason[:500]})
    return deal_response(deal, notice=f'Financial version {review.version} needs review and approval again.',
                         financial=financials.financial_status(deal))


@api_view('POST')
def financials_resolve(request, deal_id, line_id):
    deal = get_deal(request, deal_id)
    line = call(financials.resolve_conflict, deal, line_id, read_json(request).get('note'), request.user)
    audit(request, 'financials.conflict_resolved', deal, {'line': str(line.id), 'period': line.period_label,
                                                          'metric': line.metric})
    return deal_response(deal, notice=f'{line.period_label} {line.metric.upper()} conflict resolved.',
                         financial=financials.financial_status(deal))
