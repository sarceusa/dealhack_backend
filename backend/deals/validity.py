"""One validity model for every approval on a deal (the client prototype's `validity(d)`).

Each entry is {'state': current | stale | pending | missing, 'reason': str, 'step': n}:
* current - approved / done and still matches its inputs;
* stale   - it was approved, but an input changed since (the reason names what);
* pending - work exists but is not approved yet;
* missing - nothing has been done yet.

Approvals are bound to what they were made from: the approved financial review to its fingerprint, the CIM to
the financial review and interview snapshot it was built from, the listing to the CIM it was approved against,
the launch to the listing, and an administrative tier override to the tier inputs it was made against.
"""
import hashlib
import json

from . import financials


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def entry(state, reason='', step=None, derived=False):
    """`derived` marks an entry that is only out of date because an earlier step is (a cascade): it is shown on its
    step, but the home page lists the earlier step's root cause instead."""
    data = {'state': state, 'reason': reason, 'step': step}
    if derived:
        data['derived'] = True
    return data


def tier_inputs(deal):
    sde = financials.verified_sde_usd(deal)
    return {'priceType': deal.price_type or '', 'askingPrice': str(deal.asking_price or ''),
            'verifiedSde': str(sde.quantize(sde.__class__('1'))) if sde is not None else ''}


def tier_inputs_hash(deal):
    return digest(tier_inputs(deal))


def _computed_tier(deal):
    from collateral.listing_rules import tier

    return tier(deal)[0]


def _intake(deal):
    missing = [label for label, value in (('company name', deal.company_name), ('owner name', deal.owner_name),
                                          ('owner email', deal.owner_email), ('industry', deal.industry),
                                          ('business description', deal.description)) if not (value or '').strip()]
    if missing:
        return entry('missing', 'Company information incomplete: ' + ', '.join(missing), 1)
    return entry('current', step=1)


def _interview(interview):
    if interview is None:
        return entry('missing', 'No Seller Interview yet', 2), entry('missing', 'No Seller Interview yet', 2)
    approved = interview.status in ('approved', 'sent', 'in_progress', 'submitted')
    first = entry('current', step=2) if approved else entry('pending', 'Approve the Seller Interview', 2)
    from interviews.invites import invite_state

    state = invite_state(interview)
    if state['state'] == 'submitted':
        invite = entry('current', 'Submitted by the seller', 2)
    elif state['state'] == 'resend_required':
        invite = entry('stale', state['reason'] + '. Re-send the interview to the new address.', 2)
    elif state['state'] == 'failed':
        invite = entry('pending', 'The invitation email failed: ' + state['reason'], 2)
    elif state['state'] == 'draft':
        invite = entry('pending', 'Not sent to the seller yet', 2)
    else:
        invite = entry('pending', f"{state['label']}; waiting for the seller to submit", 2)
    return first, invite


def _snapshot_hash(version):
    return digest(version.snapshot) if version else ''


def validity(deal):
    from collateral.models import CimVersion, ListingVersion

    from collateral.relaunch import affects_cim, open_reopen_items

    interview = deal.interviews.order_by('-created_at').first()
    latest_launch = deal.launches.order_by('-number').first()
    result = {'intake': _intake(deal)}
    from .research import validity_entry as research_entry

    state, reason = research_entry(deal)
    result['research'] = entry(state, reason)
    result['interview'], result['invite'] = _interview(interview)

    reopened = open_reopen_items(latest_launch)
    if reopened:
        result['interview'] = entry('pending', 'Relaunch reopened: ' + ', '.join(i['label'] for i in reopened)
                                    + '. Update them and confirm in step 6.', 2)

    # Financial review
    fin = financials.financial_status(deal)
    if fin['status'] == 'missing':
        result['finReview'] = entry('missing', 'No financials entered', 3)
    elif fin['ready']:
        result['finReview'] = entry('current', f"Version {fin['version']} approved", 3)
    elif fin['staleFrom']:
        result['finReview'] = entry('stale', f"Financials changed after approval (v{fin['staleFrom']} → v{fin['version']}). "
                                             'Review and approve the current version.', 3)
    else:
        result['finReview'] = entry('pending', f"{fin['label']}: approve financial version {fin['version']}", 3)

    # CIM
    from collateral import images as cim_images

    cim = deal.cim_versions.filter(status=CimVersion.Status.APPROVED).select_related('financial_review', 'interview_version').first()
    if cim is None:
        has_any = deal.cim_versions.exists()
        result['cim'] = entry('pending' if has_any else 'missing', 'CIM not approved yet' if has_any else 'No CIM yet', 3)
    else:
        review = financials.current_review(deal)
        latest_version = interview.versions.order_by('-number').first() if interview else None
        if review is None or cim.financial_review_id != review.id:
            new = review.version if review else '?'
            result['cim'] = entry('stale', f'Financials changed after CIM approval (v{cim.financial_review.version} → v{new}). '
                                           'Rebuild and approve the CIM again.', 3)
        elif not fin['ready']:
            result['cim'] = entry('stale', 'The financial review it was built from is no longer approved.', 3)
        elif latest_version and latest_version.id != cim.interview_version_id and \
                _snapshot_hash(latest_version) != _snapshot_hash(cim.interview_version):
            result['cim'] = entry('stale', 'Seller Interview answers changed after CIM approval. Rebuild and approve the CIM again.', 3)
        elif [list(i) for i in cim_images.signature(deal)] != [list(i) for i in (cim.images or [])]:
            result['cim'] = entry('stale', 'CIM images changed after approval. Rebuild or save a new version and approve it again.', 3)
        elif affects_cim(latest_launch) and cim.approved_at < latest_launch.created_at:
            result['cim'] = entry('stale', f'Relaunch #{latest_launch.number} changed what the CIM describes: '
                                           'review and approve the CIM again.', 3)
        else:
            result['cim'] = entry('current', f'Version {cim.number} approved', 3)

    # Listing content
    listing = deal.listing_versions.filter(status=ListingVersion.Status.APPROVED).first()
    if listing is None:
        has_any = deal.listing_versions.exists()
        result['listing'] = entry('pending' if has_any else 'missing',
                                  'Listing content not approved yet' if has_any else 'No listing content yet', 4)
    elif result['cim']['state'] != 'current':
        result['listing'] = entry('stale', 'The CIM it was approved against is no longer current: ' + result['cim']['reason'], 4,
                                  derived=True)
    elif cim and listing.cim_id != cim.id:
        result['listing'] = entry('stale', f'CIM version {cim.number} was approved after this listing content. '
                                           'Review and approve the listing content again.', 4)
    elif latest_launch and latest_launch.number > 0 and listing.approved_at < latest_launch.created_at:
        result['listing'] = entry('pending', f'Relaunch #{latest_launch.number}: approve refreshed listing content', 4)
    else:
        result['listing'] = entry('current', f'Version {listing.number} approved', 4)

    # Schedule (slot + tier) and the admin package
    from collateral.calendar import primary_slot

    slot = primary_slot(latest_launch)
    info = getattr(listing, 'info', None) if listing else None
    if slot is None or latest_launch.listing_id is None:
        result['schedule'] = entry('missing', 'Launch not scheduled yet', 5)
    elif result['listing']['state'] == 'stale':
        result['schedule'] = entry('stale', 'Listing content changed status: ' + result['listing']['reason'], 5,
                                   derived=bool(result['listing'].get('derived')))
    elif listing and latest_launch.listing_id != listing.id:
        result['schedule'] = entry('stale', 'Listing content was re-approved after the launch was scheduled. Save the launch again.', 5)
    elif info and info.tier_override and info.override_inputs_hash != tier_inputs_hash(deal):
        result['schedule'] = entry('stale', 'Tier inputs changed since the administrative tier override. Confirm the tier again.', 5)
    elif info and not info.tier_override and (computed := _computed_tier(deal)) != info.tier:
        from collateral.admin_form import TIER_LABEL

        result['schedule'] = entry('stale', f'The asking price or verified earnings changed: the BBS tier is now '
                                            f'{TIER_LABEL.get(computed, computed)}. Save the launch again to update '
                                            'the admin package.', 5)
    else:
        result['schedule'] = entry('current', f'{slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}', 5)

    if result['schedule']['state'] == 'missing':
        result['package'] = entry('missing', 'Prepared when the launch is scheduled', 5)
    elif result['schedule']['state'] == 'stale':
        result['package'] = entry('stale', 'The admin package was prepared from inputs that changed. Save the launch again.', 5,
                                  derived=True)
    elif info is None or not info.form_file_id:
        result['package'] = entry('pending', 'Listing Info for Admin not prepared', 5)
    else:
        result['package'] = entry('current', 'Listing Info for Admin prepared', 5)
    return result


def blocking(deal, keys):
    """First stale/missing reason among the given entries, for refusing an action; None when all are current."""
    states = validity(deal)
    for key in keys:
        if states[key]['state'] != 'current':
            return states[key]['reason'] or f'{key} is not current'
    return None


PROGRESS_ORDER = ('intake', 'interview', 'invite', 'finReview', 'cim', 'listing', 'schedule', 'package')
STEP_COUNT = 6
BLOCK_LABEL = {'listing': 'listing content', 'schedule': 'launch', 'package': 'launch'}


def progress(deal, states=None):
    """Where a deal stands for the home page: the first step that is not done, what to do next, and the
    items that need attention (stale approvals and failed emails). Research is advisory and never counts."""
    states = states or validity(deal)
    done = sum(1 for key in PROGRESS_ORDER if states[key]['state'] == 'current')
    first = next((key for key in PROGRESS_ORDER if states[key]['state'] != 'current'), None)
    # Root causes only: a stale CIM also makes the listing and launch stale, but that is one problem, not three.
    stale = [key for key in PROGRESS_ORDER if states[key]['state'] == 'stale']
    attention = []
    for index, key in enumerate(stale):
        if states[key].get('derived'):
            continue
        follow = []
        for later in stale[index + 1:]:
            if not states[later].get('derived'):
                break
            follow.append(BLOCK_LABEL[later])
        attention.append({'key': key, 'step': states[key]['step'], 'reason': states[key]['reason'],
                          'blocks': list(dict.fromkeys(follow))})
    # A failed email delivery is reported below, in plain words, as the email it is.
    job = deal.jobs.filter(status__in=('failed', 'blocked')).exclude(kind='deliver_email').order_by('-created_at').first()
    if job and not deal.jobs.filter(kind=job.kind, status='succeeded', created_at__gt=job.created_at).exists():
        attention.append({'key': 'job', 'step': 3, 'reason': f'{job.kind} {job.status}: {job.error or "no detail"}'})
    failed = deal.emails.filter(status='failed').order_by('-created_at').first()
    if failed:
        from operations.email import friendly_error

        attention.append({'key': 'email', 'step': 2 if failed.kind.startswith('interview') else 5,
                          'reason': f'Email "{failed.subject}" was not sent: {friendly_error(failed.error) or "no detail"}'})
    return {
        'step': states[first]['step'] if first else STEP_COUNT,
        'stepCount': STEP_COUNT,
        'percent': round(100 * done / len(PROGRESS_ORDER)),
        'nextAction': states[first]['reason'] if first else 'Launch prepared. Relaunch when the listing needs a refresh.',
        'attention': attention,
    }
