"""Completion bundle (prototype renderDelivery / generateDeliverables): eight slots and one zip download.

The bundle is only produced when the CIM and the listing content are current (prototype: "allowed only if CIM and listing
are both current"). Each file in the zip is the stored, approved version; MANIFEST.json records which version every file
came from. Missing optional slots (CIM PDF, buyer Q&A) are listed in the manifest rather than invented.
"""
import io
import json
import zipfile

from django.utils import timezone

from deals.storage import file_path
from deals.validity import validity
from interviews.docx_io import export_interview

from . import listing_rules
from .listings import approved_listing, payload
from .package import artifact_check
from .qa import latest as latest_qa

SLOTS = [('cim_pptx', 'CIM (PowerPoint)'), ('cim_pdf', 'CIM (PDF)'), ('marketplace', 'Marketplace Content'),
         ('overview', 'Company Overview'), ('admin_form', 'Listing Info for Admin'), ('interview_docx', 'Seller Interview'),
         ('qa', 'Buyer Q&A pack'), ('evidence', 'Financial evidence')]


class DeliveryError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def slots(deal):
    registry = {r['type']: r for r in artifact_check(deal)['rows']}
    listing = approved_listing(deal)
    qa = deal.buyer_qa_packs.filter(approved_at__isnull=False).order_by('-number').first()
    draft_qa = latest_qa(deal)
    evidence = list(deal.files.filter(category='financial', deleted_at__isnull=True, storage_key__isnull=False))
    rows = []
    for key, label in SLOTS:
        if key in registry:
            r = registry[key]
            rows.append({'key': key, 'label': label, 'ready': r['ok'], 'required': r['required'], 'source': r['source'],
                         'detail': r['problem'] or r['fileName']})
        elif key in ('marketplace', 'overview'):
            rows.append({'key': key, 'label': label, 'ready': listing is not None, 'required': True,
                         'source': f'Listing v{listing.number}' if listing else '',
                         'detail': '' if listing else 'Listing content not approved'})
        elif key == 'qa':
            stale = draft_qa and qa and draft_qa.id != qa.id
            rows.append({'key': key, 'label': label, 'ready': qa is not None, 'required': False,
                         'source': f'Q&A v{qa.number}' if qa else '',
                         'detail': ('A newer draft is not approved yet' if stale else '') if qa else 'Optional: not approved'})
        else:
            rows.append({'key': key, 'label': label, 'ready': bool(evidence), 'required': True,
                         'source': f'{len(evidence)} file(s)', 'detail': '' if evidence else 'No financial statements uploaded'})
    state = validity(deal)
    blockers = [f"{name}: {state[key]['reason'] or state[key]['state']}" for key, name in (('cim', 'CIM'), ('listing', 'Listing content'))
                if state[key]['state'] != 'current']
    blockers += [f"{r['label']}: {r['detail']}" for r in rows if r['required'] and not r['ready']]
    return {'slots': rows, 'ready': not blockers, 'blockers': blockers}


def _add_file(archive, manifest, stored, folder, slot):
    path = file_path(stored)
    if not path.exists():
        manifest['missing'].append({'slot': slot, 'reason': f'{stored.original_name} is not on disk'})
        return
    name = f'{folder}/{stored.original_name}'
    archive.write(path, name)
    manifest['files'].append({'slot': slot, 'name': name, 'fileId': str(stored.id)})


def build_zip(deal):
    status = slots(deal)
    if not status['ready']:
        raise DeliveryError('The bundle is not ready: ' + ' · '.join(status['blockers']))
    cim = deal.cim_versions.filter(status='approved').first()
    listing = approved_listing(deal)
    info = listing.info
    interview = deal.interviews.order_by('-created_at').first()
    qa = deal.buyer_qa_packs.filter(approved_at__isnull=False).order_by('-number').first()
    manifest = {'deal': deal.code, 'codeName': deal.code_name or '', 'brand': deal.organization.name,
                'generatedAt': timezone.now().isoformat(), 'cimVersion': cim.number, 'listingVersion': listing.number,
                'interviewVersion': interview.version if interview else None, 'qaVersion': qa.number if qa else None,
                'files': [], 'missing': []}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        _add_file(archive, manifest, cim.pptx_file, '1_CIM', 'cim_pptx')
        if cim.pdf_file_id:
            _add_file(archive, manifest, cim.pdf_file, '1_CIM', 'cim_pdf')
        else:
            manifest['missing'].append({'slot': 'cim_pdf', 'reason': 'PDF conversion unavailable on this server'})
        values = payload(listing)
        archive.writestr('2_Listing/Marketplace_Content.txt', values['marketplace'])
        overview = '\n\n'.join(values['overview'][key] if key == 'intro' else f"{label}\n{values['overview'][key]}"
                               for key, label, _ in listing_rules.overview_sections(deal) if values['overview'].get(key))
        archive.writestr('2_Listing/Company_Overview.txt', overview)
        manifest['files'] += [{'slot': 'marketplace', 'name': '2_Listing/Marketplace_Content.txt'},
                              {'slot': 'overview', 'name': '2_Listing/Company_Overview.txt'}]
        _add_file(archive, manifest, info.form_file, '3_Admin', 'admin_form')
        archive.writestr('4_Interview/Seller_Interview.docx', export_interview(interview))
        manifest['files'].append({'slot': 'interview_docx', 'name': '4_Interview/Seller_Interview.docx'})
        if qa and qa.file_id:
            _add_file(archive, manifest, qa.file, '5_Buyer_QA', 'qa')
        else:
            manifest['missing'].append({'slot': 'qa', 'reason': 'Optional: no approved Buyer Q&A pack'})
        for stored in deal.files.filter(category='financial', deleted_at__isnull=True, storage_key__isnull=False):
            _add_file(archive, manifest, stored, '6_Evidence', 'evidence')
        archive.writestr('MANIFEST.json', json.dumps(manifest, indent=2))
    return buffer.getvalue(), manifest
