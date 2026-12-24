"""Turns database rows into the JSON shapes the React client expects (camelCase, `_id`)."""
from django.conf import settings

from collateral.listings import default_channels
from collateral.package import RENEWAL_OPTIONS, launch_states, package_check, reservation_history
from deals.financials import current_review, review_rows, serialize_review
from deals.permissions import usable_brands, user_role
from deals.status import deal_status
from deals.validity import progress, validity
from operations.ai import integration_status
from operations.email import friendly_error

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


def _workspace():
    from operations.launch_gate import workspace

    return workspace()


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
        'workspace': _workspace(),
        'brand': membership.organization.name if membership else '',
        'brands': [m.organization.name for m in memberships],
        # Brands this user may create deals in (the owner: every active brand).
        'brandOptions': brand_options(user),
        'mfaEnabled': user.mfa_enabled,
        'mfaSetupRequired': (not user.mfa_enabled) and user_role(user) in settings.MFA_REQUIRED_ROLES,
        'timezone': user.timezone,
        'notifyPref': user.notify_pref,
        # What the screens may promise: real AI drafting only when a provider is connected.
        'integrations': {'ai': integration_status(), 'email': {'delivers': bool(settings.EMAIL_DELIVERS)}},
    }


def stock_credit(stored):
    """The in-app credit for a free stock photo (Unsplash's guidelines); None for other files. Not printed in the CIM."""
    from collateral import stock

    provenance = stored.provenance or {}
    if stored.category != 'image' or provenance.get('provider') != 'unsplash':
        return None
    return {'photographer': provenance.get('photographer') or '', 'profileUrl': provenance.get('profileUrl') or '',
            'photoUrl': provenance.get('photoUrl') or '', 'thumbUrl': provenance.get('thumbUrl') or '',
            'unsplashUrl': stock.utm(stock.UNSPLASH_HOME)}


def serialize_file(stored):
    return {
        '_id': str(stored.id),
        'name': stored.original_name or stored.link_url or '',
        'category': stored.category,
        'mimeType': stored.mime_type,
        'size': stored.size_bytes,
        'createdAt': iso(stored.created_at),
        **({'focus': (stored.provenance or {}).get('focus') or 'center', 'cimUse': stored.cim_use or '', 'source': stored.source_platform or '', 'license': stored.license_name or '',
            'credit': stock_credit(stored), 'foundOn': (stored.provenance or {}).get('page', '') if stored.source_platform == 'company_website' else ''}
           if stored.category == 'image' else {}),
        'uploadedBy': ('Seller' if stored.uploaded_by_seller else
                       (stored.uploaded_by.full_name or stored.uploaded_by.email) if stored.uploaded_by_id else 'System'),
    }


def question_image(question):
    """A picture block's picture: {_id, width, height} (pixels, kept in settings when it was placed), else None."""
    if not question.attachment_id:
        return None
    width, height = (question.settings or {}).get('imageSize') or (None, None)
    return {'_id': str(question.attachment_id), 'width': width, 'height': height}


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
        # Changes whenever the answer changes (seller, AI or broker); the editor sends it back so a save made from an
        # older copy does not undo an answer given since (replace_questions keeps it).
        'rowVersion': question.row_version,
        'image': question_image(question),
        'chartType': chart_type(question),
        'addedBy': (question.settings or {}).get('addedBy'),  # 'seller': a block the seller added (A4)
    }


def chart_type(question):
    """A chart block's chart type (bar, line or pie); None for other blocks."""
    if question.kind != 'chart':
        return None
    from interviews.charts import chart_type_of

    return chart_type_of(question)


def serialize_suggestion(suggestion):
    return {'_id': str(suggestion.id), 'text': suggestion.text, 'answer': suggestion.answer, 'status': suggestion.status}


def serialize_interview(interview):
    from interviews.docx_io import workbook_payload
    from interviews.editorial import editor_state as editorial_state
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
        'editorial': editorial_state(interview),  # INT-05: the Editor Agent's findings (broker only)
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


def serialize_cim_page(page):
    """A stored CIM page for the client. Empty key/layout and no blocks mean a plain text page; sending the page back
    unchanged saves the same content (no new version)."""
    return {'title': page.get('title', ''), 'body': page.get('body', ''), 'key': page.get('key', ''),
            'section': page.get('section', ''), 'layout': page.get('layout', ''), 'blocks': page.get('blocks') or [],
            'headline': page.get('headline', ''), 'researchItemIds': page.get('research_item_ids') or [],
            'points': page.get('points') or [], 'snapshot': page.get('snapshot') or [], 'factEdits': page.get('fact_edits') or {},
            'sourcesNote': page.get('sources_note', ''), 'template': page.get('template', ''), 'lede': page.get('lede', ''),
            'numbered': bool(page.get('numbered')), 'estimates': bool(page.get('estimates')),
            'slide': page.get('slide'), 'renderFileId': page.get('render_file_id')}


def cim_quality(cim):
    """{sourcesFileId, reportFileId, costUsd, unsupported} of a version's internal files, or None before its review ends."""
    from collateral.editor import job_for

    found = ((job_for(cim).checkpoint or {}) if cim and job_for(cim) else {}).get('quality')
    if not found:
        return None
    return {'sourcesFileId': found['files'].get('sources'), 'reportFileId': found['files'].get('report'),
            'costUsd': found['meta'].get('aiCostUsd'), 'unsupported': (found['meta'].get('sources') or {}).get('no source found', 0)}


def serialize_cim(deal, cim):
    from collateral import images as cim_images
    from collateral.cim import CATEGORY_NAMES, SCOPES, financials_current, financials_state, render_state
    from collateral.editor import CATEGORY as EDITOR, editor_state, split_message
    from collateral.models import ReviewItem
    from collateral.writer import writer_state

    def finding(f):
        message, fix = split_message(f.message) if f.category == EDITOR else (f.message, '')
        return {'_id': str(f.id), 'severity': f.severity, 'check': f.check_type, 'message': message, 'fix': fix,
                'source': 'editor' if f.category == EDITOR else 'checks', 'page': f.page_number, 'status': f.status,
                'waiverReason': f.waiver_reason or '',
                'waivedBy': (f.waived_by.full_name or f.waived_by.email) if f.waived_by else None}

    versions = list(deal.cim_versions.order_by('-number'))
    data = {
        'status': cim.status if cim else 'not started',
        'writer': writer_state(deal),  # the AI writer's run: its step, progress and the 15-minute target
        'editor': editor_state(deal),  # the Principal Editor's review of the latest version
        'number': cim.number if cim else 0,
        'pages': [serialize_cim_page(p) for p in (cim.pages if cim else [])],
        'slides': [{'fileId': s['file'], 'page': s.get('page'), 'kind': s.get('kind', ''), 'label': s.get('label', '')} for s in (cim.slides or [])] if cim else [],
        # Pages without keys were built before the page outline (B3): the page offers a rebuild from the inputs.
        'legacyFormat': bool(cim and cim.pages) and not any(isinstance(p, dict) and p.get('key') for p in cim.pages),
        'pptxFileId': str(cim.pptx_file_id) if cim and cim.pptx_file_id else None,
        'pdfFileId': str(cim.pdf_file_id) if cim and cim.pdf_file_id else None,
        'render': render_state(cim) if cim else {'status': 'none', 'error': ''},
        'quality': cim_quality(cim),  # the source manifest, the quality report and what the version cost
        'financialsCurrent': financials_current(deal, cim) if cim else None,  # False: "Update financial pages"
        'financialsChange': financials_state(deal, cim) if cim else 'none',  # why: 'changed' figures, or a 'redraw' of the same ones
        # False when images were placed, changed or removed since this version was built ("Apply images").
        'imagesCurrent': ([list(i) for i in cim_images.signature(deal)] == [list(i) for i in (cim.images or [])]) if cim else True,
        # {file id: why} of placed pictures this version does not show (D94).
        'unshownPictures': cim_images.unshown_pictures(deal, cim) if cim else {},
        # Placed pictures on a cover, logo or page changed since this version: not in the CIM as placed until applied (D97).
        'pendingPictures': cim_images.pending_pictures(deal, cim) if cim else [],
        'categories': CATEGORY_NAMES,
        'scopes': [{'value': value, 'label': label} for value, label in SCOPES],
        'versions': [{'version': v.number, 'status': v.status, 'createdAt': iso(v.created_at),
                      'pptxFileId': str(v.pptx_file_id) if v.pptx_file_id else None,
                      'pdfFileId': str(v.pdf_file_id) if v.pdf_file_id else None,
                      'approvedAt': iso(v.approved_at),
                      'approvedBy': (v.approved_by.full_name or v.approved_by.email) if v.approved_by else None,
                      'notes': f'{v.status}' + (f' · approved {v.approved_at:%Y-%m-%d}' if v.approved_at else '')}
                     for v in versions],
        'revisionRequests': [{'_id': str(r.id), 'instruction': r.message, 'status': r.status, 'page': r.page_number,
                              'category': r.category or '', 'scope': r.scope or ''}
                             for r in ReviewItem.objects.filter(deal=deal, kind='revision').order_by('-created_at')[:30]],
        'findings': [finding(f) for f in (ReviewItem.objects.filter(cim=cim, kind='finding').select_related('waived_by')
                                          .order_by('created_at') if cim else [])],
    }
    # A version made, or a review finished, while this was being read: read it again. A reply that mixes two versions looks
    # like nothing is running, and the page would stop asking for news.
    newest = deal.cim_versions.order_by('-number').first()
    if newest is not None and (cim is None or (newest.id, newest.updated_at) != (cim.id, cim.updated_at)):
        return serialize_cim(deal, newest)
    return data


def serialize_listings(deal, listing):
    from collateral import listing_rules, listing_writer
    from collateral.listings import ai_untouched, broker_edited, full_check, payload, relaunch_compare

    common = {'writer': listing_writer.writer_state(deal),
              'sections': [{'key': key, 'label': label, 'required': required}
                           for key, label, required in listing_rules.overview_sections(deal)]}
    if listing is None:
        return {'status': 'draft', 'number': 0, 'marketplace': '', 'overview': {k: '' for k in listing_rules.OVERVIEW_KEYS},
                'websiteTitle': '', 'bbsTitle': '', 'bbsSubtitle': '', 'issues': [], 'warnings': [], 'relaunchCompare': None,
                'aiDraft': False, 'edited': False, **common}
    data = {'_id': str(listing.id), 'status': listing.status, 'number': listing.number, **payload(listing),
            'approvedAt': iso(listing.approved_at), 'aiDraft': ai_untouched(listing), 'edited': broker_edited(listing),
            **common}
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
        'isSynthetic': deal.is_synthetic,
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
    data['status'] = deal_status(deal, states)  # the one status shown wherever the deal's status appears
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
                    'acceptedAt': iso(e.accepted_at), 'error': friendly_error(e.error)}
                   for e in deal.emails.order_by('-created_at')[:20]],
        'firstCall': first_call,
        'files': [serialize_file(f) for f in files if f.storage_key],
        'financials': review_rows(current_review(deal)),
        'financialReview': serialize_review(deal),
        'validity': states,
        'launch': serialize_launch(launches[-1]) if launches else None,
        'renewalOptions': RENEWAL_OPTIONS,
        'launchDefaults': {'channels': default_channels(deal.organization)},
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
