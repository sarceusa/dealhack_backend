"""Steps 4-6: listing content, admin launch package, relaunch."""
from django.http import JsonResponse

from collateral import listing_rules, listings, package

from .interview_views import deal_response
from deals.permissions import deal_role

from .views import ApiError, api_view, audit, get_deal, read_json


def call(func, *args):
    try:
        return func(*args)
    except listings.ListingError as exc:
        if exc.extra:
            return JsonResponse({'error': str(exc), **exc.extra}, status=exc.status)
        raise ApiError(str(exc), status=exc.status)


@api_view('PATCH')
def listings_save(request, deal_id):
    deal = get_deal(request, deal_id)
    result = call(listings.save_draft, deal, read_json(request), request.user)
    if isinstance(result, JsonResponse):
        return result
    listing, issues = result
    audit(request, 'listing.saved', deal, {'version': listing.number, 'issues': len(issues)})
    notice = 'Listing draft saved.' if not issues else f'Listing draft saved with {len(issues)} issue(s) to resolve.'
    return deal_response(deal, notice=notice, issues=listing_rules.messages(issues))


@api_view('POST')
def listings_generate(request, deal_id):
    """GENERATE LISTING CONTENT / Regenerate draft: the AI writes the draft from the approved CIM (collateral.listing_
    writer). Refused with {confirm: true} when the open draft has edits, unless {replace: true}."""
    from collateral import listing_writer

    deal = get_deal(request, deal_id)
    data = read_json(request)
    job = call(listing_writer.start, deal, bool(data.get('replace')))
    if isinstance(job, JsonResponse):
        return job
    audit(request, 'listing.generate_requested', deal, {'job': str(job.id), 'replace': bool(data.get('replace'))})
    state = listing_writer.writer_state(deal)
    notices = {'done': 'The AI wrote the listing draft. Review and edit it before approval.',
               'failed': state['message'], 'blocked': state['message']}
    return deal_response(deal, notice=notices.get(state['state'], 'The AI is writing the listing draft…'))


@api_view('POST')
def listings_ai_edit(request, deal_id):
    """The "Ask AI to change" box: the AI's version of one part of the draft, checked. Nothing is saved: the page
    previews it and the broker applies it to the editor, which autosaves."""
    from collateral import listing_writer
    from operations.ai import quick_calls

    deal = get_deal(request, deal_id)
    data = read_json(request)
    with quick_calls():  # inside the request: one try, no waiting out a rate limit
        result = call(listing_writer.propose_edit, deal, data.get('target'), data.get('instruction'), data.get('text'))
    if isinstance(result, JsonResponse):
        return result
    audit(request, 'listing.ai_edit_proposed', deal, {'target': result['target'],
                                                      'instruction': ' '.join(str(data.get('instruction')).split())[:300]})
    return JsonResponse(result)


@api_view('POST')
def listings_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    listing = call(listings.approve, deal, request.user)
    if isinstance(listing, JsonResponse):
        return listing
    schedule = listing.schedule
    slot = schedule['slot']
    audit(request, 'listing.approved', deal, {'version': listing.number, 'tier': listing.info.tier,
                                              'slot': f'{slot.slot_date} {slot.period}' if slot else None,
                                              'packageComplete': schedule['check']['complete'] if slot else None})
    if slot is None:
        notice = ('Listing content approved and locked. No email blast slot is free in the coming weeks, so none was '
                  'reserved: choose a date in Step 5.')
    else:
        notice = ('Listing content approved and locked. ' + _package_notice(slot, schedule['email'], schedule['check'])
                  + ' Change the date, channels or extra dates in Step 5; the package is then sent again, marked (Updated).')
    return deal_response(deal, notice=notice)


def _moved_notice(slot):
    """"The PM email blast on … was already booked; AM on … was reserved instead." when the calendar moved it (5-11)."""
    asked = getattr(slot, 'moved_from', None)
    if not asked:
        return ''
    day, period = asked
    return (f'The {period.upper()} email blast on {day:%a %b %d, %Y} was already booked; '
            f'{slot.period.upper()} on {slot.slot_date:%a %b %d, %Y} was reserved instead.')


def _package_notice(slot, email, check):
    when = f'{slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}'
    reserved = _moved_notice(slot) or f'Email blast reserved for {when}.'
    if not check['complete']:
        return (f'{reserved} The admin package is incomplete, so it was not sent: '
                + ' · '.join(f['message'] for f in check['missing']))
    if email is None:
        return (f'{reserved} No administrator address is configured for this brand, so the admin email was not sent; '
                'download the Listing Info form instead.')
    return f'{reserved} {_email_notice(email)}'


def _email_notice(email):
    """What happened to the admin email: sent now, or already sent and unchanged (never claimed as sent twice)."""
    if getattr(email, 'unchanged', False):
        return (f'The admin package is unchanged since the last email to {", ".join(email.recipients)}, '
                'so it was not sent again.')
    return f'Listing Info for Admin sent to {", ".join(email.recipients)}.'


@api_view('PATCH')
def launch_save(request, deal_id):
    deal = get_deal(request, deal_id)
    result = call(listings.save_launch, deal, read_json(request), request.user)
    if isinstance(result, JsonResponse):
        return result
    launch, slot, form, email, check = result
    moved = getattr(slot, 'moved_from', None)
    audit(request, 'launch.saved', deal, {'launch': launch.number, 'slot': f'{slot.slot_date} {slot.period}',
                                          'movedFrom': f'{moved[0]} {moved[1]}' if moved else None,
                                          'packageComplete': check['complete']})
    return deal_response(deal, notice=_package_notice(slot, email, check))


@api_view('POST')
def launch_event(request, deal_id):
    deal = get_deal(request, deal_id)
    data = read_json(request)
    try:
        launch = package.record_event(deal, data.get('kind'), data.get('note'), request.user)
    except package.PackageError as exc:
        raise ApiError(str(exc), status=exc.status)
    kind = data.get('kind')
    audit(request, f'launch.{kind}', deal, {'launch': launch.number, 'note': str(data.get('note') or '')[:200]})
    return deal_response(deal, notice=f'{package.EVENT_KINDS[kind]} recorded.')


@api_view('GET')
def launch_calendar(request, deal_id):
    deal = get_deal(request, deal_id)
    try:
        return JsonResponse(package.calendar_month(deal.organization, request.user, request.GET.get('month')))
    except package.PackageError as exc:
        raise ApiError(str(exc), status=exc.status)


@api_view('POST')
def relaunch_start(request, deal_id):
    deal = get_deal(request, deal_id)
    result = call(listings.relaunch, deal, read_json(request), request.user)
    if isinstance(result, JsonResponse):
        return result
    launch, plan = result
    effects = plan['effects']
    audit(request, 'deal.relaunched', deal, {'launch': launch.number, 'material': launch.has_material_changes,
                                             'areas': launch.areas, 'price': str(launch.new_asking_price or '')})
    parts = [f'Relaunch #{launch.number} started.']
    if effects['priceChange']:
        parts.append(f"Asking price set to ${float(effects['priceChange']):,.0f}.")
    if effects['revokeCim']:
        parts.append('The CIM was withdrawn: rebuild and approve it.')
    if effects['financialReReview']:
        parts.append('Review and approve the financials again.')
    if effects['reopen']:
        parts.append('Reopened: ' + ', '.join(i['label'] for i in effects['reopen']) + '. Confirm them once updated.')
    parts.append('Then prepare and approve fresh listing content.')
    return deal_response(deal, notice=' '.join(parts), nextStep=effects['nextStep'])


@api_view('POST')
def relaunch_confirm(request, deal_id, area):
    deal = get_deal(request, deal_id)
    launch = call(listings.confirm_reopened, deal, area, request.user)
    if isinstance(launch, JsonResponse):
        return launch
    audit(request, 'relaunch.reopen_confirmed', deal, {'launch': launch.number, 'area': area})
    return deal_response(deal, notice='Marked as updated.')


@api_view('POST')
def tier_override(request, deal_id):
    deal = get_deal(request, deal_id)
    if deal_role(request.user, deal) not in ('admin', 'owner'):
        raise ApiError('Only an administrator of this brand can override the BBS tier', status=403)
    info = call(listings.override_tier, deal, read_json(request), request.user)
    if isinstance(info, JsonResponse):
        return info
    audit(request, 'listing.tier_override', deal, {'tier': info.tier, 'override': info.tier_override,
                                                   'reason': info.override_reason or ''})
    notice = (f'Tier set to {info.tier} by administrative override.' if info.tier_override
              else 'Override removed; the computed tier applies.')
    return deal_response(deal, notice=notice)


@api_view('GET')
def listing_versions(request, deal_id):
    deal = get_deal(request, deal_id)
    return JsonResponse({'versions': listings.version_rows(deal)})


@api_view('GET')
def listing_version(request, deal_id, number):
    deal = get_deal(request, deal_id)
    result = call(listings.version_detail, deal, number)
    return result if isinstance(result, JsonResponse) else JsonResponse(result)


@api_view('POST')
def listings_reopen(request, deal_id):
    deal = get_deal(request, deal_id)
    listing = call(listings.reopen, deal, request.user)
    if isinstance(listing, JsonResponse):
        return listing
    audit(request, 'listing.reopened', deal, {'version': listing.number})
    return deal_response(deal, notice=f'Version {listing.number} opened as a draft from the approved listing. '
                                      'The approved version stays in use until you approve the new one.')


@api_view('POST')
def launch_package(request, deal_id):
    deal = get_deal(request, deal_id)
    result = call(listings.prepare_package, deal, request.user)
    if isinstance(result, JsonResponse):
        return result
    form, email, check = result
    audit(request, 'launch.package_prepared', deal, {'complete': check['complete'], 'emailed': bool(email)})
    if not check['complete']:
        notice = 'Package prepared but incomplete, so it was not sent: ' + ' · '.join(m['message'] for m in check['missing'])
    elif email is None:
        notice = 'Package prepared. No administrator address is configured for this brand; download the form instead.'
    else:
        notice = f'Package prepared. {_email_notice(email)}'
    return deal_response(deal, notice=notice)


@api_view('POST')
def launch_blasts(request, deal_id):
    deal = get_deal(request, deal_id)
    slot = call(listings.add_blast, deal, read_json(request), request.user)
    if isinstance(slot, JsonResponse):
        return slot
    moved = getattr(slot, 'moved_from', None)
    audit(request, 'launch.extra_blast_added', deal, {'slot': f'{slot.slot_date} {slot.period}',
                                                      'movedFrom': f'{moved[0]} {moved[1]}' if moved else None})
    return deal_response(deal, notice=_moved_notice(slot) or
                         f'Extra email blast reserved for {slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}.')


@api_view('DELETE')
def launch_blast(request, deal_id, slot_id):
    deal = get_deal(request, deal_id)
    slot = call(listings.remove_blast, deal, slot_id, request.user)
    if isinstance(slot, JsonResponse):
        return slot
    audit(request, 'launch.extra_blast_released', deal, {'slot': f'{slot.slot_date} {slot.period}'})
    return deal_response(deal, notice='Extra blast date released.')
