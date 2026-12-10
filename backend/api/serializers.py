"""Turns database rows into the JSON shapes the React client expects (camelCase, `_id`)."""
from django.conf import settings

from collateral.package import RENEWAL_OPTIONS, launch_states, package_check, reservation_history
from deals.financials import current_review, review_rows, serialize_review
from deals.permissions import usable_brands, user_role
from deals.validity import progress, validity
from operations.ai import integration_status

# First-call material is stored as text/link rows in deals_stored_file; original_name says which part it is.
FIRST_CALL_PARTS = {
    'transcript': 'First-call transcript',
    'summary': 'First-call summary',
    'link': 'Meeting link',
    'notes': 'First-call notes',
}


def iso(value):
    return value.isoformat() if value else None


def money(value):
    return float(value) if value is not None else None


def brand_options(user):
    return list(usable_brands(user).values_list('name', flat=True))


def serialize_user(user):
    # Only active memberships of active brands count, so `brand` is always one of `brandOptions` (or empty).
    memberships = user.memberships.filter(is_active=True, organization__is_active=True).select_related('organization')
    membership = memberships.order_by('created_at').first()
    return {
        '_id': str(user.id),
        'id': str(user.id),
        'name': user.full_name or user.email,
        'email': user.email,
        'role': user_role(user),
        'brand': membership.organization.name if membership else '',
        'brands': [m.organization.name for m in memberships],
        # Brands this user may create deals in (the owner: every active brand).
        'brandOptions': brand_options(user),
        'mfaEnabled': user.mfa_enabled,
        'mfaSetupRequired': (not user.mfa_enabled) and user_role(user) in settings.MFA_REQUIRED_ROLES,
        'timezone': user.timezone,
        'notifyPref': user.notify_pref,
        # What the screens may promise: real AI drafting only when a provider is connected.
        'integrations': {'ai': integration_status()},
    }


def serialize_file(stored):
    return {
        '_id': str(stored.id),
        'name': stored.original_name or stored.link_url or '',
        'category': stored.category,
        'mimeType': stored.mime_type,
        'size': stored.size_bytes,
        'createdAt': iso(stored.created_at),
        **({'cimUse': stored.cim_use or '', 'source': stored.source_platform or '', 'license': stored.license_name or ''}
           if stored.category == 'image' else {}),
        'uploadedBy': ('Seller' if stored.uploaded_by_seller else
                       (stored.uploaded_by.full_name or stored.uploaded_by.email) if stored.uploaded_by_id else 'System'),
    }


def serialize_question(question):
    return {
        '_id': str(question.id),
        'text': question.prompt,
        'answer': question.answer or '',
        'section': question.section_title,
        'required': question.is_required,
        'answerState': question.answer_state,
        # 'From intake: …', 'AI draft from: …', 'Broker edit', 'Seller', …: where a suggested answer came from.
        'prefillSource': question.prefill_source or '',
        'kind': question.kind,
        'columns': question.columns or [],
        'allowNa': question.allow_na,
        'naReason': question.na_reason or '',
    }


def serialize_suggestion(suggestion):
    return {'_id': str(suggestion.id), 'text': suggestion.text, 'answer': suggestion.answer, 'status': suggestion.status}


def serialize_interview(interview):
    from interviews.docx_io import workbook_payload
    from interviews.invites import invite_state
    from interviews.prefill import editor_state
    from interviews.services import progress

    complete, total = progress(interview)
    return {
        '_id': str(interview.id),
        'status': interview.status,
        'version': interview.version,
        'workbook': workbook_payload(interview),  # the editor's pages look like the Word file
        'ai': editor_state(interview),
        'questions': [serialize_question(q) for q in interview.questions.all()],
        'suggestions': [serialize_suggestion(s) for s in interview.suggestions.all()],
        'progress': {'complete': complete, 'total': total},
        'approvedAt': iso(interview.approved_at),
        'sentAt': iso(interview.sent_at),
        'openedAt': iso(interview.invite_opened_at),
        'submittedAt': iso(interview.submitted_at),
        'inviteExpiresAt': iso(interview.invite_expires_at),
        'invite': invite_state(interview),
    }


def serialize_cim(deal, cim):
    from collateral import images as cim_images
    from collateral.cim import CATEGORY_NAMES, design_of, render_state
    from collateral.models import ReviewItem
    from collateral.pptx_builder import DESIGNS

    versions = list(deal.cim_versions.order_by('-number'))
    data = {
        'status': cim.status if cim else 'not started',
        'number': cim.number if cim else 0,
        'pages': [{'title': p.get('title', ''), 'body': p.get('body', ''), 'renderFileId': p.get('render_file_id')}
                  for p in (cim.pages if cim else [])],
        'pptxFileId': str(cim.pptx_file_id) if cim and cim.pptx_file_id else None,
        'pdfFileId': str(cim.pdf_file_id) if cim and cim.pdf_file_id else None,
        'render': render_state(cim) if cim else {'status': 'none', 'error': ''},
        # False when images were placed, changed or removed since this version was built ("Apply images").
        'imagesCurrent': ([list(i) for i in cim_images.signature(deal)] == [list(i) for i in (cim.images or [])]) if cim else True,
        'design': design_of(cim),
        'designs': [{'key': k, 'name': d['name'], 'note': d['note'], 'primary': '#' + d['primary'], 'accent': '#' + d['accent']}
                    for k, d in DESIGNS.items()],
        'categories': CATEGORY_NAMES,
        'versions': [{'version': v.number, 'status': v.status, 'createdAt': iso(v.created_at), 'design': design_of(v),
                      'pptxFileId': str(v.pptx_file_id) if v.pptx_file_id else None,
                      'pdfFileId': str(v.pdf_file_id) if v.pdf_file_id else None,
                      'approvedAt': iso(v.approved_at),
                      'approvedBy': (v.approved_by.full_name or v.approved_by.email) if v.approved_by else None,
                      'notes': f'{v.status}' + (f' · approved {v.approved_at:%Y-%m-%d}' if v.approved_at else '')}
                     for v in versions],
        'revisionRequests': [{'_id': str(r.id), 'instruction': r.message, 'status': r.status, 'page': r.page_number,
                              'category': r.category or ''}
                             for r in ReviewItem.objects.filter(deal=deal, kind='revision').order_by('-created_at')[:30]],
        'findings': [{'_id': str(f.id), 'severity': f.severity, 'check': f.check_type, 'message': f.message,
                      'page': f.page_number, 'status': f.status, 'waiverReason': f.waiver_reason or '',
                      'waivedBy': (f.waived_by.full_name or f.waived_by.email) if f.waived_by else None}
                     for f in (ReviewItem.objects.filter(cim=cim, kind='finding').select_related('waived_by')
                               .order_by('created_at') if cim else [])],
    }
    return data


def serialize_listings(deal, listing):
    from collateral import listing_rules
    from collateral.listings import full_check, payload, relaunch_compare

    if listing is None:
        return {'status': 'draft', 'number': 0, 'marketplace': '', 'overview': {k: '' for k in listing_rules.OVERVIEW_KEYS},
                'websiteTitle': '', 'bbsTitle': '', 'bbsSubtitle': '', 'issues': [], 'warnings': [], 'relaunchCompare': None}
    data = {'_id': str(listing.id), 'status': listing.status, 'number': listing.number, **payload(listing),
            'approvedAt': iso(listing.approved_at)}
    info = getattr(listing, 'info', None) if listing.status == 'approved' else None
    tier, reason = listing_rules.tier(deal)
    representation = listing_rules.representation(deal)
    data.update({
        'tier': info.tier if info else tier, 'tierReason': info.tier_reason if info else reason,
        'computedTier': tier, 'computedTierReason': reason,
        'tierOverride': ({'tier': info.tier_override, 'reason': info.override_reason or '',
                          'evidenceFileId': str(info.override_evidence_id) if info.override_evidence_id else None,
                          'by': (info.override_by.full_name or info.override_by.email) if info.override_by else None,
                          'at': iso(info.override_at)} if info and info.tier_override else None),
        'representation': representation,
        'formFileId': str(info.form_file_id) if info and info.form_file_id else None,
    })
    checks = [] if listing.status == 'approved' else full_check(deal, payload(listing))
    data['issues'] = listing_rules.blocking(checks)
    data['warnings'] = [message for blocking, message in checks if not blocking]
    data['relaunchCompare'] = relaunch_compare(deal, payload(listing))
    return data


def serialize_launch(launch):
    from collateral.calendar import primary_slot

    slot = primary_slot(launch)
    return {'_id': str(launch.id), 'number': launch.number, 'channels': launch.channels,
            'renewalInstructions': launch.renewal_instructions,
            'blastDate': slot.slot_date.isoformat() if slot else '', 'blastPeriod': slot.period.upper() if slot else 'AM',
            'slotStatus': slot.status if slot else None, 'createdAt': iso(launch.created_at),
            'extraBlasts': [{'_id': str(s.id), 'date': s.slot_date.isoformat(), 'period': s.period.upper(), 'status': s.status}
                            for s in launch.slots.filter(is_extra=True).exclude(status='released').order_by('slot_date', 'period')],
            'packages': list(reversed(launch.packages or []))}


def serialize_deal(deal, detail=False):
    interview = deal.interviews.order_by('-created_at').first()
    cim = deal.cim_versions.order_by('-number').first()
    listing = deal.listing_versions.order_by('-number').first()
    data = {
        '_id': str(deal.id),
        'code': deal.code,
        'companyName': deal.company_name,
        'website': deal.website,
        'sellerName': deal.owner_name,
        'sellerEmail': deal.owner_email,
        'sellerPhone': deal.owner_phone or '',
        'brand': deal.organization.name,
        'businessType': deal.industry,
        'description': deal.description,
        'initialNotes': deal.broker_notes or '',
        'descriptor': deal.descriptor or '',
        'anonymityTerms': deal.anonymity_terms or [],
        'askingPrice': money(deal.asking_price),
        'earnings': money(deal.reported_earnings),
        'openPrice': deal.price_type == 'open',
        'stage': deal.stage,
        'brokerName': deal.broker.full_name or deal.broker.email,
        'brokerId': str(deal.broker_id),
        'createdAt': iso(deal.created_at),
        'updatedAt': iso(deal.updated_at),
        'interview': {'status': interview.status} if interview else None,
        'cim': {'status': cim.status} if cim else {'status': 'not started'},
        'listings': {'status': listing.status} if listing else {'status': 'draft'},
    }
    states = validity(deal)
    data['progress'] = progress(deal, states)
    if not detail:
        return data

    files = list(deal.files.filter(deleted_at__isnull=True).select_related('uploaded_by').order_by('created_at'))
    first_call = {}
    for part, label in FIRST_CALL_PARTS.items():
        row = next((f for f in files if f.category == 'first_call' and f.original_name == label and not f.storage_key), None)
        first_call[part] = (row.link_url or row.text_content or '') if row else ''

    if interview:
        data['interview'] = serialize_interview(interview)
    launches = list(deal.launches.order_by('number'))
    data.update({
        'emails': [{'_id': str(e.id), 'kind': e.kind, 'to': e.recipients, 'subject': e.subject, 'status': e.status,
                    'acceptedAt': iso(e.accepted_at), 'error': e.error or ''}
                   for e in deal.emails.order_by('-created_at')[:20]],
        'firstCall': first_call,
        'files': [serialize_file(f) for f in files if f.storage_key],
        'financials': review_rows(current_review(deal)),
        'financialReview': serialize_review(deal),
        'validity': states,
        'launch': serialize_launch(launches[-1]) if launches else None,
        'renewalOptions': RENEWAL_OPTIONS,
        'reservations': reservation_history(deal) if launches else [],
        'relaunches': [{'number': x.number, 'materialChanges': x.has_material_changes, 'notes': x.change_notes or '',
                        'areas': x.areas or [], 'newAskingPrice': money(x.new_asking_price), 'reopen': x.reopen or [],
                        'createdAt': iso(x.created_at)} for x in launches if x.number > 0],
    })
    data['cim'] = serialize_cim(deal, cim)
    data['listings'] = serialize_listings(deal, listing)
    if launches:
        check = package_check(deal)
        data['launchPackage'] = check
        data['launchStates'] = launch_states(deal, check)
        data['launchEvents'] = launches[-1].events or []
    else:
        data['launchPackage'], data['launchStates'], data['launchEvents'] = None, [], []
    return data
