"""Editable 16:9 PowerPoint from CIM pages, plus the geometry plan used for deterministic layout checks.

Layout is decided by code (brand colours from the organisation, fixed safe areas); the AI only writes text.
This is the generic starter template; brand-specific premium templates plug in through TEMPLATES.
"""
import io

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Inches, Pt

from dealhack.services.layout import validate_slide

WIDTH, HEIGHT = 13.333, 7.5
DEFAULT_THEME = {'primary': '142B4C', 'accent': 'C8A24A', 'text': '1D2433', 'muted': '6B7385'}
TEMPLATES = {'generic-16x9': {}}
# The prototype's six CIM design directions (G1.6.2 CIM_DESIGNS): palette, heading font and a one-line note.
DESIGNS = {
    'harbor': {'name': 'Harbor Navy', 'note': 'Classic navy and teal; banded headers; balanced text and tables',
               'primary': '12344D', 'accent': '1F7F8F', 'text': '26394A', 'muted': '6B7385', 'font': 'Calibri'},
    'slate': {'name': 'Executive Slate', 'note': 'Charcoal with gold accents; restrained, boardroom feel',
              'primary': '2B2F36', 'accent': 'B8913A', 'text': '2B2F36', 'muted': '6E6A60', 'font': 'Georgia'},
    'teal': {'name': 'Modern Teal', 'note': 'Bright teal and mint; open layout for digital businesses',
             'primary': '0F6E74', 'accent': '29B39B', 'text': '1F3B3D', 'muted': '5F7A7C', 'font': 'Segoe UI'},
    'evergreen': {'name': 'Evergreen', 'note': 'Forest green and sand; suited to established operators',
                  'primary': '1F4D3A', 'accent': 'C49A5A', 'text': '24372E', 'muted': '6B7A70', 'font': 'Cambria'},
    'signal': {'name': 'Signal Blue', 'note': 'Royal blue with sky accents; large figures for financial stories',
               'primary': '1D3F8F', 'accent': '3B8FE0', 'text': '1F2C45', 'muted': '66708A', 'font': 'Segoe UI Semibold'},
    'copper': {'name': 'Copper Ledger', 'note': 'Burgundy and copper; ledger-style tables for detail-heavy deals',
               'primary': '5B1F2E', 'accent': 'B5653A', 'text': '3A2329', 'muted': '7A6468', 'font': 'Garamond'},
}
DEFAULT_DESIGN = 'harbor'


def _rgb(hex_value):
    return RGBColor.from_string(hex_value.lstrip('#').upper())


def theme_for(organization, design=None):
    """Brand theme, with the chosen design direction's palette on top when one is given."""
    rules = organization.listing_rules or {}
    theme = {**DEFAULT_THEME, 'font': 'Calibri', **(rules.get('cim_theme') or {})}
    if design in DESIGNS:
        theme.update({k: v for k, v in DESIGNS[design].items() if k not in ('name', 'note')})
    return theme


# Picture slots (inches). The cover picture fills the right panel edge to edge (outside the text safe area on
# purpose, so it is not a checked element); a page picture sits beside a narrower body.
COVER_PICTURE = {'x': 6.2, 'y': 0, 'w': WIDTH - 6.2, 'h': HEIGHT}
PAGE_PICTURE = {'x': 8.3, 'y': 1.55, 'w': 4.4, 'h': 5.2}


def plan_pages(deal, pages, cover_image=False, page_images=()):
    """Return the slide plan: one dict per slide with positioned elements (inches)."""
    text_w = 5.0 if cover_image else 11.7
    plan = [{
        'kind': 'cover', 'picture': COVER_PICTURE if cover_image else None,
        'elements': [
            {'name': 'cover title', 'x': 0.8, 'y': 2.3, 'w': text_w, 'h': 1.4 if not cover_image else 2.2,
             'text': deal.code_name or 'Confidential Information Memorandum'},
            {'name': 'cover subtitle', 'x': 0.8, 'y': 3.8 if not cover_image else 4.6, 'w': text_w, 'h': 0.8,
             'text': f'Presented by {deal.organization.name}'},
        ],
    }]
    for number, page in enumerate(pages, start=1):
        pictured = number in page_images
        body_w = 7.4 if pictured else 12.1
        elements = [
            {'name': f'page {number} title', 'x': 0.6, 'y': 0.45, 'w': 12.1, 'h': 0.9, 'text': page.get('title', '')},
            {'name': f'page {number} body', 'x': 0.6, 'y': 1.55, 'w': body_w, 'h': 5.2, 'text': page.get('body', '')},
            {'name': f'page {number} footer', 'x': 0.6, 'y': 6.85, 'w': 12.1, 'h': 0.35, 'text': f'Confidential · {number}'},
        ]
        if pictured:
            elements.append({'name': f'page {number} picture', **PAGE_PICTURE})
        plan.append({'kind': 'content', 'page': number, 'elements': elements})
    return plan


def layout_findings(plan):
    """[(page_number or None, message)] from the deterministic geometry checks."""
    findings = []
    for slide in plan:
        for problem in validate_slide(slide, width=WIDTH, height=HEIGHT):
            findings.append((slide.get('page'), problem))
        if slide['kind'] == 'content' and not slide['elements'][1]['text'].strip():
            findings.append((slide['page'], 'page has no body text'))
    return findings


def _textbox(slide, element, size, color, bold=False, font=None):
    box = slide.shapes.add_textbox(Inches(element['x']), Inches(element['y']), Inches(element['w']), Inches(element['h']))
    frame = box.text_frame
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    for index, line in enumerate(str(element['text']).split('\n')):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = line
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = _rgb(color)
        if font:
            run.font.name = font
    return box


def _picture(slide, data, box):
    slide.shapes.add_picture(io.BytesIO(data), Inches(box['x']), Inches(box['y']), Inches(box['w']), Inches(box['h']))


def build_pptx(deal, pages, design=None, images=None):
    """Return (pptx bytes, slide plan). `images` = {'cover': jpeg bytes | None, 'pages': {n: jpeg bytes}},
    already cropped to the slot's shape (collateral.images.prepare)."""
    images = images or {'cover': None, 'pages': {}}
    theme = theme_for(deal.organization, design)
    font = theme.get('font')
    plan = plan_pages(deal, pages, cover_image=bool(images.get('cover')), page_images=set(images.get('pages') or {}))
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Inches(WIDTH), Inches(HEIGHT)
    blank = presentation.slide_layouts[6]
    for spec in plan:
        slide = presentation.slides.add_slide(blank)
        if spec['kind'] == 'cover':
            background = slide.background.fill
            background.solid()
            background.fore_color.rgb = _rgb(theme['primary'])
            if spec.get('picture'):
                _picture(slide, images['cover'], spec['picture'])
                rule = slide.shapes.add_shape(1, Inches(6.2), Inches(0), Inches(0.08), Inches(HEIGHT))
                rule.fill.solid()
                rule.fill.fore_color.rgb = _rgb(theme['accent'])
                rule.line.fill.background()
            _textbox(slide, spec['elements'][0], 40 if not spec.get('picture') else 34, 'FFFFFF', bold=True, font=font)
            _textbox(slide, spec['elements'][1], 20, theme['accent'], font=font)
            continue
        bar = slide.shapes.add_shape(1, Inches(0), Inches(0), Inches(WIDTH), Inches(0.18))
        bar.fill.solid()
        bar.fill.fore_color.rgb = _rgb(theme['primary'])
        bar.line.fill.background()
        title, body, footer = spec['elements'][:3]
        if len(spec['elements']) > 3:
            _picture(slide, images['pages'][spec['page']], spec['elements'][3])
        _textbox(slide, title, 28, theme['primary'], bold=True, font=font)
        _textbox(slide, body, 14, theme['text'], font=font)
        _textbox(slide, footer, 10, theme['muted'], font=font)
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue(), plan
