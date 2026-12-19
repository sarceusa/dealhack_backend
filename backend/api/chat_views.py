"""PORT-08: GET/POST deals/<id>/chat, the deal-aware assistant (operations.chat)."""
from django.http import JsonResponse

from operations import chat
from operations.ai import AiBlocked
from operations.models import ChatMessage

from .views import ApiError, api_view, get_deal, read_json


@api_view('GET', 'POST')
def deal_chat(request, deal_id):
    deal = get_deal(request, deal_id)
    if request.method == 'POST':
        try:
            asked, answer = chat.ask(deal, request.user, read_json(request).get('question'))
        except ValueError as exc:
            raise ApiError(str(exc))
        except (AiBlocked, RuntimeError) as exc:
            raise ApiError(f'The assistant could not answer right now: {exc}', status=503)
        return JsonResponse({'messages': [chat.serialize(asked), chat.serialize(answer)]})
    messages = ChatMessage.objects.filter(deal=deal, audio_file__isnull=True).select_related('user').order_by('-created_at', 'role')[:60]  # same instant: question first
    return JsonResponse({'messages': [chat.serialize(m) for m in reversed(list(messages))]})
