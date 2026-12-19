"""PORT-08: deal chat with document awareness (D63).

The assistant answers a broker's question from this deal's authorized sources only: the intake and first call, the
seller interview, the financial review, the deal's live text files and voice notes, Fathom call summaries, the latest
CIM and listing copy. Sources are cut into chunks; the chunks that share the most words with the question (and the
recent conversation) go to the model, numbered, and the answer cites them. A change request comes back as a
suggestion ({target, instruction}) that the broker sends through the existing CIM revision or listing step, never
applied by the chat itself."""
import json
import re

from django.db import transaction

from .ai import ai_complete, extract_json, quick_calls
from .models import ChatMessage

TASK = 'deal_chat'
CHUNK = 1200        # characters per chunk
TOP = 8             # chunks sent with a question
HISTORY = 6         # earlier messages sent for context
QUESTION_LIMIT = 2000
STOP = set('the a an and or of to in on for with is are was were be by as at it its this that what which who how '
           'when does do did from their they them there about into than then also not any our your you we i'.split())

SYSTEM = (
    'You are the deal assistant for an M&A broker. Answer ONLY from the numbered sources about this deal. Cite every '
    'fact with its source number in square brackets, e.g. [2]. If the sources do not say, answer that the deal '
    'material does not cover it; never guess figures, names or dates. Keep answers short and plain. If the broker asks '
    'to change the CIM or the listing, do not rewrite it yourself: return a revision with target "cim" or "listing" '
    'and a one-sentence instruction. Reply with JSON only: {"answer": str, "citations": [int], '
    '"revision": {"target": "cim"|"listing", "instruction": str} or null}.')


def _words(text):
    return {w for w in re.findall(r'[a-z0-9$%]{3,}', (text or '').lower()) if w not in STOP}


def sources(deal):
    """[{label, text, fileId?}] for the deal, in a fixed order."""
    from collateral.cim import latest as latest_cim
    from collateral.composition import outline_text
    from collateral.models import ListingVersion
    from deals.models import CallRecord, StoredFile
    from interviews.context import deal_material, render_material

    found = [{'label': 'Deal intake and first call', 'text': render_material(deal_material(deal))}]
    interview = deal.interviews.order_by('-created_at').first()
    if interview is not None:
        answered = [f'{q.section_title} — {q.prompt}\nAnswer: {q.answer}' for q in interview.questions.all()
                    if (q.answer or '').strip() and q.kind == 'question']
        if answered:
            found.append({'label': 'Seller interview', 'text': '\n\n'.join(answered)})
    review = deal.financial_reviews.order_by('-version').first()
    if review is not None:
        lines = [f'{l.period_label} {l.metric}: {l.amount} {review.currency}' + (f' ({l.description})' if l.description else '')
                 for l in review.lines.order_by('period_label', 'metric')]
        if lines:
            found.append({'label': f'Financial review v{review.version} ({review.get_status_display()})', 'text': '\n'.join(lines)})
    from .voice import notes_text

    spoken = notes_text(deal)
    if spoken:
        found.append({'label': 'Broker voice notes', 'text': spoken})
    for call in CallRecord.objects.filter(deal=deal).exclude(summary__isnull=True).order_by('-started_at')[:10]:
        found.append({'label': f'Fathom call: {call.title}', 'text': call.summary})
    for stored in (StoredFile.objects.filter(deal=deal, deleted_at__isnull=True).exclude(text_content__isnull=True)
                   .exclude(text_content='').order_by('created_at')):
        found.append({'label': stored.original_name or stored.get_category_display(), 'text': stored.text_content,
                      'fileId': str(stored.id)})
    cim = latest_cim(deal)
    if cim is not None:
        found.append({'label': f'CIM v{cim.number}', 'text': outline_text(deal, cim)})
    listing = ListingVersion.objects.filter(deal=deal).order_by('-number').first()
    if listing is not None:
        overview = '\n'.join(f'{k}: {v}' for k, v in (listing.overview or {}).items() if isinstance(v, str) and v.strip())
        found.append({'label': f'Listing copy v{listing.number}', 'text': f'{listing.marketplace}\n\n{overview}'.strip()})
    return [s for s in found if (s['text'] or '').strip()]


def chunks(found):
    out = []
    for source in found:
        text = re.sub(r'[ \t]+', ' ', source['text']).strip()
        for start in range(0, len(text), CHUNK):
            out.append({**source, 'text': text[start:start + CHUNK]})
    return out


def retrieve(question, pieces, context=''):
    """The TOP chunks sharing the most words with the question (then the recent conversation); the deal intake
    always comes along so a vague question still has the basics."""
    asked, around = _words(question), _words(context)
    scored = [(len(asked & _words(p['text'])) * 3 + len(around & _words(p['text'])), -i, p) for i, p in enumerate(pieces)]
    best = [p for score, _, p in sorted(scored, reverse=True) if score > 0][:TOP]
    intake = next((p for p in pieces if p['label'] == 'Deal intake and first call'), None)
    if intake is not None and intake not in best:
        best = best[:TOP - 1] + [intake]  # best matches first; the basics last
    return best


def serialize(message):
    return {'_id': str(message.id), 'role': message.role, 'content': message.content, 'sources': message.cited_files,
            'suggestion': message.suggestion or None, 'audioFileId': str(message.audio_file_id) if message.audio_file_id else None,
            'by': message.user.full_name if message.user_id else None, 'createdAt': message.created_at.isoformat()}


def _validate(text):
    try:
        data = extract_json(text)
    except ValueError:
        return 'Reply with the JSON object only.'
    if not isinstance(data, dict) or not isinstance(data.get('answer'), str) or not data['answer'].strip():
        return 'The JSON needs a non-empty "answer".'
    return None


def ask(deal, user, question):
    """Answer the question; saves and returns (question message, answer message). Raises ValueError for an empty
    question and the AI errors (AiBlocked, RuntimeError) when no model can answer."""
    question = (question or '').strip()[:QUESTION_LIMIT]
    if not question:
        raise ValueError('Type a question first.')
    earlier = list(ChatMessage.objects.filter(deal=deal, audio_file__isnull=True).order_by('-created_at', 'role')[:HISTORY])[::-1]
    history = [{'role': m.role, 'content': m.content[:1500]} for m in earlier]
    picked = retrieve(question, chunks(sources(deal)), ' '.join(m['content'] for m in history[-2:]))
    numbered = [{'n': i, 'label': p['label'], 'text': p['text']} for i, p in enumerate(picked, start=1)]
    request = {'deal': f'{deal.company_name} ({deal.code})', 'question': question, 'history': history, 'sources': numbered}
    with quick_calls():  # inside a web request: never wait out a provider's rate limit (review I3)
        text = ai_complete(TASK, 'Answer from these sources.\n' + json.dumps(request, ensure_ascii=False), system=SYSTEM,
                           deal=deal, validate=_validate, use_cache=False)
    data = extract_json(text)
    cited = []
    for n in data.get('citations') or []:
        if isinstance(n, int) and 1 <= n <= len(picked) and all(c['n'] != n for c in cited):
            source = picked[n - 1]
            if any(c['label'] == source['label'] and c.get('fileId') == source.get('fileId') for c in cited):
                continue  # several excerpts of one source: listed once
            cited.append({'n': n, 'label': source['label'], **({'fileId': source['fileId']} if source.get('fileId') else {})})
    revision = data.get('revision') if isinstance(data.get('revision'), dict) else None
    suggestion = ({'target': revision['target'], 'instruction': str(revision.get('instruction') or question)[:1000]}
                  if revision and revision.get('target') in ('cim', 'listing') else {})
    with transaction.atomic():
        asked = ChatMessage.objects.create(deal=deal, user=user, role=ChatMessage.Role.USER, content=question)
        answer = ChatMessage.objects.create(deal=deal, role=ChatMessage.Role.ASSISTANT, content=data['answer'].strip(),
                                            cited_files=cited, suggestion=suggestion)
    return asked, answer
