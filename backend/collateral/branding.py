"""A brokerage's own CIM content (D88): its notice, About text, contacts, footer, source-note rule and logo, checked so
one brokerage's name never appears in another's document. Nothing here names a brokerage: every name comes from the
organizations in the database.

* The Important Notice: the brand's own text. A short one is completed with the standard confidentiality language (in
  the brand's name), so every CIM carries a full notice.
* Text that names another brokerage (the Notice, About, footer or contacts of DealPipe naming "Website Closer") is left
  out of the deck and reported as Critical, which blocks approval until the owner corrects the brand's settings.
"""
import io
import re
from pathlib import Path

from django.conf import settings
from PIL import Image

SHORT_NOTICE = 200
CONTACT_FIELDS = ('name', 'title', 'email', 'phone', 'website', 'address')
SOURCE_NOTES = ('footer', 'none')
WHERE = 'The owner corrects it in Owner → Brands → CIM text.'

STANDARD_NOTICE = (
    'Confidentiality: This memorandum has been prepared by {brand} on behalf of the company\'s owners and is provided only '
    'to parties who have agreed to keep it confidential. It may not be copied, distributed or used for any purpose other '
    'than evaluating a possible transaction.',
    'Information and independent assessment: The information has been supplied by the company and its owners. {brand} has '
    'not independently verified it and makes no representation or warranty, express or implied, as to its accuracy or '
    'completeness. Recipients should rely on their own investigation and professional advisers.',
    'Financial information: Historical figures come from the company\'s records and may be unaudited. Adjusted earnings '
    'include adjustments described in this memorandum. Statements about the future are opportunities, not forecasts or '
    'guarantees.',
    'No offer: This memorandum is not an offer to sell or a solicitation of an offer to buy. Any transaction will be '
    'governed only by signed definitive agreements.',
)


def _flat(text):
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(text or '').lower()).split())


def other_brands(organization):
    """The names of the other brokerages in the system."""
    return list(type(organization).objects.exclude(id=organization.id).values_list('name', flat=True))


def named_brand(text, names, own=''):
    """The other brokerage a text names, or None. Spacing, punctuation, case and a final "s" do not matter ("Website
    Closer" is Website Closers)."""
    flat, joined = _flat(text), _flat(text).replace(' ', '')
    mine = _flat(own).replace(' ', '')
    for name in names:
        stem = _flat(name).replace(' ', '').rstrip('s')
        if len(stem) < 5 or stem in mine:
            continue
        if stem in joined and re.search(r'\b' + r'\s*'.join(map(re.escape, _flat(name).rstrip('s').split())), flat):
            return name
    return None


def standard_notice(name):
    return '\n\n'.join(part.format(brand=name) for part in STANDARD_NOTICE)


def _saturation(r, g, b):
    return (max(r, g, b) - min(r, g, b)) / 255


def palette_from_logo(data):
    """{'primary', 'accent'} (hex) from a logo's own colours, for a brand with no colours set; {} for a logo without any. The
    primary carries white text, so a light colour is darkened until it does; the accent is the logo's strongest colour of another
    hue, or the same colour as printed when the logo has one."""
    from colorsys import rgb_to_hsv

    from .pptx_builder import _mix, contrast

    try:
        with Image.open(io.BytesIO(data)) as image:
            image = image.convert('RGBA')
            image.thumbnail((160, 160))
            pixels = [p[:3] for p in image.getdata() if p[3] > 200]
    except (OSError, ValueError):
        return {}
    groups = {}
    for r, g, b in pixels:
        if min(r, g, b) > 232:  # the paper
            continue
        hue = 'dark' if max(r, g, b) < 60 else 'grey' if _saturation(r, g, b) < 0.18 else round(rgb_to_hsv(r / 255, g / 255, b / 255)[0] * 12) % 12
        groups.setdefault(hue, []).append((r, g, b))
    inked = sum(len(v) for v in groups.values())
    kept = {k: v for k, v in groups.items() if len(v) >= inked * 0.04}

    def middle(found):  # the commonest shade of a group, so soft edges do not wash it out
        shades = {}
        for p in found:
            shades.setdefault(tuple(c // 24 for c in p), []).append(p)
        most = max(shades.values(), key=len)
        return '%02X%02X%02X' % tuple(round(sum(p[i] for p in most) / len(most)) for i in range(3))
    colours = sorted(((len(v), middle(v)) for k, v in kept.items() if k not in ('dark', 'grey')), reverse=True)
    if not colours:
        return {}
    printed = colours[0][1]
    if len(colours) == 1 and 'dark' in kept:
        return {'primary': middle(kept['dark']), 'accent': printed}
    primary = printed
    while contrast(primary, 'FFFFFF') < 8:
        primary = _mix(primary, '000000', 0.12)
    accent = next((c for _n, c in colours[1:] if contrast(c, primary) >= 1.8), None) or (printed if contrast(printed, primary) >= 1.5 else _mix(printed, 'FFFFFF', 0.35))
    return {'primary': primary, 'accent': accent}


def logo_bytes(organization):
    if not getattr(organization, 'logo_key', ''):
        return None
    try:
        return (Path(settings.PRIVATE_MEDIA_ROOT) / organization.logo_key).read_bytes()
    except OSError:
        return None


def brand_content(organization):
    """{'name', 'notice', 'about', 'contact', 'footer', 'sourceNotes', 'logo', 'logoSize', 'findings'}: what the deck uses
    of the brand's settings, and what is wrong with them ([(severity, message)])."""
    rules, findings = organization.writing_rules or {}, []
    names = other_brands(organization)
    contact = rules.get('cimContact') if isinstance(rules.get('cimContact'), dict) else {}
    contact = {k: str(contact.get(k) or '').strip()[:200] for k in CONTACT_FIELDS}

    def own(key, label):
        text = str(rules.get(key) or '').strip()
        other = named_brand(text, names, organization.name) if text else None
        if other:
            findings.append(('critical', f"The brand's {label} names another brokerage ({other}), so it was left out of this "
                                         f"{organization.name} CIM. {WHERE}"))
            return ''
        return text

    notice, about, footer = own('cimNotice', 'Important Notice'), own('cimAbout', 'About Us text'), own('cimFooter', 'footer')
    extra = own('cimConfidentiality', 'confidentiality text')
    other = named_brand(' '.join(v for k, v in contact.items() if k != 'address'), names, organization.name)
    if other:
        findings.append(('critical', f"The brand's contact details name another brokerage ({other}), so they were left out of "
                                     f"this {organization.name} CIM. {WHERE}"))
        contact = {k: '' for k in CONTACT_FIELDS}
    if len(notice) < SHORT_NOTICE:
        findings.append(('minor', f"The brand has {'a short' if notice else 'no'} Important Notice, so the standard notice "
                                  f"completes it. {WHERE.replace('corrects', 'can change')}"))
        standard = standard_notice(organization.name)
        if notice and '\n' not in notice and ': ' not in notice:  # one plain line opens the first titled paragraph
            title, _sep, text = standard.partition(': ')
            notice = f'{title}: {notice} {text}'
        else:
            notice = '\n\n'.join(part for part in (notice, standard) if part)
    if extra:
        notice += '\n\n' + extra
    if not about and not any(f[1].startswith("The brand's About Us") for f in findings):
        findings.append(('major', 'The brand has no About Us text, so the CIM\'s contact page has only the contact details. '
                                  'The owner adds it in Owner → Brands → CIM text.'))
    content = {'name': organization.name, 'notice': notice, 'about': about, 'contact': contact, 'footer': footer[:60],
               'sourceNotes': rules.get('cimSourceNotes') if rules.get('cimSourceNotes') in SOURCE_NOTES else 'footer',
               'logo': None, 'logoSize': None, 'findings': findings}
    if organization.logo_key:
        try:
            data = (Path(settings.PRIVATE_MEDIA_ROOT) / organization.logo_key).read_bytes()
            with Image.open(io.BytesIO(data)) as image:
                content['logo'], content['logoSize'] = data, image.size
        except (OSError, ValueError):
            findings.append(('major', "The brand's logo file could not be read, so the CIM has no logo. The owner uploads it "
                                      'again in Owner → Brands.'))
    return content
