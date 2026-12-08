"""'Listing Info for Admin' Word form, laid out like the approved Listing Info emails (LST-05)."""
import io

from docx import Document
from docx.shared import Pt

TIER_LABEL = {'showcase': 'Showcase', 'diamond': 'Diamond', 'needs_confirmation': 'Needs administrative confirmation'}
# Renewal instruction for the BBS listing: a controlled list (prototype RENEWAL_OPTIONS). Tiers other than Diamond
# always use the first option.
RENEWAL_OPTIONS = [
    'No Auto Renew on Diamond – Email me',
    'Auto Renew Once then cancel – Email me',
    'Auto Renew 1 Time Only (twice total) – Email me',
]
DEFAULT_RENEWAL = RENEWAL_OPTIONS[0]


def _ordinal(day):
    suffix = 'th' if 11 <= day % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')
    return f'{day}{suffix}'


def blast_text(launch, slot):
    if slot is None:
        return '__________________'
    return f'{slot.period.upper()} - {slot.slot_date:%b} {_ordinal(slot.slot_date.day)}'


def channel_text(channels):
    names = [{'BizBuySell': 'BBS'}.get(c, c) for c in channels or []]
    return ', '.join(names) + ', etc.' if names else 'None selected'


def lines(info, launch=None, slot=None, representation=None):
    renewal = (launch.renewal_instructions.strip() if launch and launch.renewal_instructions else '') or DEFAULT_RENEWAL
    channels = (launch.channels if launch and launch.channels else info.channels)
    rep = representation or {'heading': 'This Company is Represented by:', 'brand': '', 'specialty': ''}
    return [
        ('field', 'Approved:', channel_text(channels)),
        ('field', 'BBS Listing:', f'{TIER_LABEL.get(info.tier, info.tier)} ({renewal})'),
        ('field', 'Email Blast:', blast_text(launch, slot)),
        ('label', 'Website Title:', info.website_title),
        ('label', 'BBS & All Other Sites Title (<70 characters):', info.bbs_title),
        ('label', 'BBS Subtitle:', info.bbs_subtitle),
        ('label', 'Description:', 'Website: Company Profile +\nAll Other Sites: Intro +'),
        ('label', rep['heading'], f"{rep['brand']}\n{rep['specialty']}"),
    ]


def build(deal, info, launch=None, slot=None, representation=None):
    document = Document()
    style = document.styles['Normal']
    style.font.name = 'Calibri'
    style.font.size = Pt(11)
    for kind, label, value in lines(info, launch, slot, representation):
        if kind == 'field':
            paragraph = document.add_paragraph()
            paragraph.add_run(label).bold = True
            paragraph.add_run('\t' + value)
        else:
            document.add_paragraph().add_run(label).bold = True
            for line in value.split('\n'):
                document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
