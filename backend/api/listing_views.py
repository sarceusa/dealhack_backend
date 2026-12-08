"""Steps 4-6: listing content, admin launch package, relaunch."""
from django.http import JsonResponse

from collateral import listing_rules, listings, package

from .interview_views import deal_response
from deals.permissions import user_role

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
def listings_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    listing = call(listings.approve, deal, request.user)
    if isinstance(listing, JsonResponse):
        return listing
    audit(request, 'listing.approved', deal, {'version': listing.number, 'tier': listing.info.tier})
    return deal_response(deal, notice='Listing content approved and locked. The Listing Info for Admin form is ready; '
                                      'schedule the launch in the next step.')


@api_view('PATCH')
def launch_save(request, deal_id):
    deal = get_deal(request, deal_id)
    result = call(listings.save_launch, deal, read_json(request), request.user)
    if isinstance(result, JsonResponse):
        return result
    launch, slot, form, email, check = result
    audit(request, 'launch.saved', deal, {'launch': launch.number, 'slot': f'{slot.slot_date} {slot.period}',
                                          'packageComplete': check['complete']})
    when = f'{slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}'
    if not check['complete']:
        notice = (f'Email blast reserved for {when}. The admin package is incomplete, so it was not sent: '
                  + ' · '.join(f['message'] for f in check['missing']))
    elif email is None:
        notice = (f'Email blast reserved for {when}. No administrator address is configured for this brand, '
                  'so the admin email was not sent; download the Listing Info form instead.')
    else:
        notice = f'Email blast reserved for {when}. Listing Info for Admin sent to {", ".join(email.recipients)}.'
    return deal_response(deal, notice=notice)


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
    if user_role(request.user) not in ('admin', 'owner'):
        raise ApiError('Only an administrator can override the BBS tier', status=403)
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
        notice = f'Package prepared and sent to {", ".join(email.recipients)}.'
    return deal_response(deal, notice=notice)


@api_view('POST')
def launch_blasts(request, deal_id):
    deal = get_deal(request, deal_id)
    slot = call(listings.add_blast, deal, read_json(request), request.user)
    if isinstance(slot, JsonResponse):
        return slot
    audit(request, 'launch.extra_blast_added', deal, {'slot': f'{slot.slot_date} {slot.period}'})
    return deal_response(deal, notice=f'Extra email blast reserved for {slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}.')


@api_view('DELETE')
def launch_blast(request, deal_id, slot_id):
    deal = get_deal(request, deal_id)
    slot = call(listings.remove_blast, deal, slot_id)
    if isinstance(slot, JsonResponse):
        return slot
    audit(request, 'launch.extra_blast_released', deal, {'slot': f'{slot.slot_date} {slot.period}'})
    return deal_response(deal, notice='Extra blast date released.')
