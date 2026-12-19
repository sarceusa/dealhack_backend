"""PORT-06: GET deals/<id>/progress, the deal's work in progress (operations.progress)."""
from django.http import JsonResponse

from operations.progress import deal_progress

from .views import api_view, get_deal


@api_view('GET')
def deal_progress_view(request, deal_id):
    deal = get_deal(request, deal_id)
    return JsonResponse(deal_progress(deal))
