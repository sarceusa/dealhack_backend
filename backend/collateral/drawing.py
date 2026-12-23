"""Drawing primitives of renderer j1 (D90). A page composition (collateral.compositions) is a list of elements, each a dict
with a name, a role and its box in inches; draw() puts one on a slide as a native, editable PowerPoint object. Nothing here
knows what a page is about, and nothing above it touches python-pptx.

Roles: words (paragraphs of runs), shape (a filled or outlined shape), free (a freeform: a state, a flow band), line (a rule or
an arrow), graph (a native chart with its data), grid (a native table), photo.
Colours are names from tokens(): one ramp of the brand's primary colour, one accent, two greys."""
import colorsys
import io

from lxml import etree
from PIL import Image
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from . import measure
from .pptx_builder import WHITE, _flat, _keep_colour_below_zero, _mix, _rgb, contrast

ALIGN = {'left': PP_ALIGN.LEFT, 'right': PP_ALIGN.RIGHT, 'center': PP_ALIGN.CENTER}
ANCHOR = {'top': MSO_ANCHOR.TOP, 'middle': MSO_ANCHOR.MIDDLE, 'bottom': MSO_ANCHOR.BOTTOM}
SHAPES = {'rect': MSO_SHAPE.RECTANGLE, 'pill': MSO_SHAPE.ROUNDED_RECTANGLE, 'step': MSO_SHAPE.PENTAGON,
          'chevron': MSO_SHAPE.CHEVRON, 'oval': MSO_SHAPE.OVAL}


def shade(primary, lightness, most=0.46):
    """The primary colour at another lightness, still a colour: mixing with white alone turns a dark blue into grey."""
    h, _l, s = colorsys.rgb_to_hls(*(int(primary[i:i + 2], 16) / 255 for i in (0, 2, 4)))
    return ''.join(f'{round(c * 255):02X}' for c in colorsys.hls_to_rgb(h, lightness, min(s, most)))


def _readable(colour, field):
    """The colour as text on a dark field: lightened until it reads (4.5:1)."""
    for _step in range(12):
        if contrast(colour, field) >= 4.5:
            return colour
        colour = _mix(colour, WHITE, 0.15)
    return WHITE


def tokens(theme):
    """The colours a composition may use, from the brand's theme: a five-step ramp of the primary (p1 the full colour, p5 a
    wash), the accent (kept for the figure that makes the point), text greys and the hairline."""
    paper, primary = theme['background'], theme['heading'] if theme.get('dark') else theme['primary']
    steps = (0.72, 0.5, 0.3) if theme.get('dark') else (0.44, 0.71, 0.88)
    return {'paper': paper, 'p1': primary, 'p2': shade(primary, steps[0]), 'p3': shade(primary, steps[1]), 'p4': shade(primary, steps[2]), 'p5': theme['tint'], 'accent': theme['accent'], 'accentText': theme['accentText'],
            'accentWash': _mix(theme['accent'], paper, 0.82), 'ink': theme['text'], 'grey': theme['muted'], 'hair': _mix(primary, paper, 0.86),
            'white': WHITE, 'accentOnField': _readable(theme['accent'], theme['primary']), 'field': theme['primary'], 'fieldSoft': _mix(theme['primary'], WHITE, 0.72), 'font': theme['font']}


def on(fill, t):
    """The text colour that reads on a fill."""
    return 'white' if contrast(t.get(fill, fill), WHITE) >= 3.2 else 'ink'


def box(name, role, x, y, w, h, **extra):
    return {'name': name, 'role': role, 'x': round(x, 3), 'y': round(y, 3), 'w': round(w, 3), 'h': round(h, 3), **extra}


def run(text, size=11, colour='ink', bold=False, spacing=0):
    return {'text': str(text), 'size': size, 'colour': colour, 'bold': bold, 'spacing': spacing}


def para(*runs, align='left', after=0, bullet=False, leading=1.0):
    return {'runs': [r if isinstance(r, dict) else run(r) for r in runs], 'align': align, 'after': after, 'bullet': bullet,
            'leading': leading}


def words(name, x, y, w, h, *paras, anchor='top', **extra):
    paras = [p if 'runs' in p else para(p) for p in paras]
    return box(name, 'words', x, y, w, h, paras=paras, anchor=anchor, text='\n'.join(plain(p) for p in paras), **extra)


def plain(paragraph):
    return ''.join(r['text'] for r in paragraph['runs'])


BULLET_INDENT = 0.14


# The type scale of every page. Nothing a buyer reads is smaller than NOTE, except the page footer.
LEAD, BODY, TABLE, LABEL, NOTE, FOOTER = 14, 12.5, 11.5, 11, 10, 9


def height_of(paras, width):
    """The height in inches the paragraphs take in a box this wide."""
    total = 0.0
    for p in paras:
        size = max(r['size'] for r in p['runs'])
        room = width - (BULLET_INDENT if p.get('bullet') else 0)
        lines = measure.line_count(plain(p), max(room, 0.2), size, all(r['bold'] for r in p['runs']))
        total += lines * size * measure.LEADING * p.get('leading', 1.0) / 72 + p.get('after', 0) / 72
    return total


# ---- drawing -----------------------------------------------------------------------------------------------------------

def _colour(t, name):
    return _rgb(t.get(name, name))


def _write(paragraph, spec, t):
    paragraph.alignment = ALIGN[spec.get('align', 'left')]
    if spec.get('after'):
        paragraph.space_after = Pt(spec['after'])
    if spec.get('leading', 1.0) != 1.0:
        paragraph.line_spacing = spec['leading']
    if spec.get('bullet'):
        properties = paragraph._p.get_or_add_pPr()
        indent = Inches(BULLET_INDENT)
        properties.set('marL', str(indent))
        properties.set('indent', str(-indent))
        colour = etree.SubElement(properties, qn('a:buClr'))
        etree.SubElement(colour, qn('a:srgbClr'), val=str(_colour(t, 'accent')))
        etree.SubElement(properties, qn('a:buFont'), typeface='Arial')
        etree.SubElement(properties, qn('a:buChar'), char='•')
    for part in spec['runs']:
        piece = paragraph.add_run()
        piece.text = part['text']
        font = piece.font
        font.size, font.bold, font.name = Pt(part['size']), bool(part['bold']), t['font']
        font.color.rgb = _colour(t, part['colour'])
        if part.get('spacing'):
            font._rPr.set('spc', str(part['spacing']))


def _words(slide, e, t):
    shape = slide.shapes.add_textbox(Inches(e['x']), Inches(e['y']), Inches(e['w']), Inches(e['h']))
    frame = shape.text_frame
    frame.word_wrap, frame.auto_size = True, MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = ANCHOR[e.get('anchor', 'top')]
    for index, spec in enumerate(e['paras']):
        _write(frame.paragraphs[0] if index == 0 else frame.add_paragraph(), spec, t)
    return shape


def _shape(slide, e, t):
    shape = slide.shapes.add_shape(SHAPES[e.get('form', 'rect')], Inches(e['x']), Inches(e['y']), Inches(e['w']), Inches(e['h']))
    _flat(shape)
    if e.get('fill'):
        shape.fill.solid()
        shape.fill.fore_color.rgb = _colour(t, e['fill'])
    else:
        shape.fill.background()
    if e.get('edge'):
        shape.line.color.rgb, shape.line.width = _colour(t, e['edge']), Pt(e.get('weight', 0.75))
    else:
        shape.line.fill.background()
    if e.get('form') == 'pill':
        shape.adjustments[0] = 0.5
    if e.get('form') in ('step', 'chevron'):
        shape.adjustments[0] = e.get('point', 0.32)
    if e.get('paras'):
        frame = shape.text_frame
        frame.word_wrap = True
        frame.margin_left, frame.margin_right = Inches(e.get('inset', 0.1)), Inches(0.05)
        frame.margin_top = frame.margin_bottom = 0
        frame.vertical_anchor = ANCHOR[e.get('anchor', 'middle')]
        for index, spec in enumerate(e['paras']):
            _write(frame.paragraphs[0] if index == 0 else frame.add_paragraph(), spec, t)
    return shape


def _free(slide, e, t):
    """A freeform of one outline; `points` are fractions of the element's box."""
    points = [(e['x'] + px * e['w'], e['y'] + py * e['h']) for px, py in e['points']]
    builder = slide.shapes.build_freeform(Inches(points[0][0]), Inches(points[0][1]), scale=1.0)
    builder.add_line_segments([(Inches(x), Inches(y)) for x, y in points[1:]], close=True)
    shape = _flat(builder.convert_to_shape())
    shape.fill.solid()
    shape.fill.fore_color.rgb = _colour(t, e['fill'])
    if e.get('edge'):
        shape.line.color.rgb, shape.line.width = _colour(t, e['edge']), Pt(e.get('weight', 0.5))
    else:
        shape.line.fill.background()
    return shape


def _line(slide, e, t):
    """A straight line from (x, y) to (x + w, y + h); `arrow` puts a head at its end, `dash` breaks it."""
    line = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(e['x']), Inches(e['y']), Inches(e['x'] + e['w']), Inches(e['y'] + e['h']))
    _flat(line)
    line.line.color.rgb, line.line.width = _colour(t, e.get('colour', 'hair')), Pt(e.get('weight', 0.75))
    properties = line.line._get_or_add_ln()
    if e.get('dash'):
        etree.SubElement(properties, qn('a:prstDash'), val='sysDash')
    if e.get('arrow'):
        etree.SubElement(properties, qn('a:tailEnd'), type='triangle', w='med', len='med')
    return line


# ---- tables ------------------------------------------------------------------------------------------------------------

def _edges(cell, t, under=None, weight=0.75, over=None):
    """Only the horizontal rules a bank's table has."""
    properties = cell._tc.get_or_add_tcPr()
    fills = [c for c in properties if c.tag in (qn('a:solidFill'), qn('a:noFill'))]
    for child in list(properties):
        if child.tag in (qn('a:lnL'), qn('a:lnR'), qn('a:lnT'), qn('a:lnB')) or child in fills:
            properties.remove(child)
    for side, colour in (('a:lnL', None), ('a:lnR', None), ('a:lnT', over), ('a:lnB', under)):
        line = etree.SubElement(properties, qn(side), w=str(int(Pt(weight)) if colour else 0))
        if colour:
            etree.SubElement(etree.SubElement(line, qn('a:solidFill')), qn('a:srgbClr'), val=str(_colour(t, colour)))
        else:
            etree.SubElement(line, qn('a:noFill'))
    for fill in fills:  # the schema wants the fill after the lines
        properties.append(fill)


def _grid(slide, e, t):
    """columns: [{'label', 'w', 'align'}]; rows: [[cell]], a cell a text, a run or a paragraph. Options: size, heights (row
    heights, the heading first), strong (rows in bold with a rule above), tint (a column that stands out), label (the first
    column in grey), head (False: no heading row)."""
    columns, rows, size = e['columns'], e['rows'], e.get('size', 10.5)
    head = 1 if e.get('head', True) else 0
    frame = slide.shapes.add_table(len(rows) + head, len(columns), Inches(e['x']), Inches(e['y']), Inches(e['w']), Inches(e['h']))
    table = frame.table
    table.first_row, table.horz_banding = bool(head), False
    style = table._tbl.tblPr.find(qn('a:tableStyleId'))
    if style is not None:
        style.text = '{2D5ABB26-0587-4C30-8999-92F81FD0307C}'  # no style, no grid: every line below is ours
    for index, column in enumerate(columns):
        table.columns[index].width = Inches(column['w'])
    for index, height in enumerate(e['heights']):
        table.rows[index].height = Inches(height)

    def fill_cell(r, c, spec, under, weight, over=None):
        cell = table.cell(r, c)
        cell.margin_left = Inches(0 if c == 0 and not e.get('inset') else 0.07)
        cell.margin_right = Inches(0.07)
        cell.margin_top = cell.margin_bottom = Inches(0.02)
        cell.vertical_anchor = ANCHOR[e.get('anchor', 'middle')]
        if e.get('tint') == c:
            cell.fill.solid()
            cell.fill.fore_color.rgb = _colour(t, 'p5')
        else:
            cell.fill.background()
        cell.text_frame.word_wrap = True
        _write(cell.text_frame.paragraphs[0], spec, t)
        _edges(cell, t, under, weight, over)
    if head:
        for c, column in enumerate(columns):
            fill_cell(0, c, para(run(column['label'], e.get('headSize', 9), 'grey', True), align=column.get('align', 'left')), 'p1', 1.0)
    for r, row in enumerate(rows):
        strong = r in (e.get('strong') or ())
        for c, value in enumerate(row):
            if isinstance(value, dict) and 'runs' in value:
                spec = {**value, 'align': value.get('align') if value.get('align') != 'left' else columns[c].get('align', 'left')}
            else:
                part = value if isinstance(value, dict) else run(value, size, 'grey' if e.get('label') and c == 0 else 'ink',
                                                                 strong or (bool(e.get('lead')) and c == 0))
                spec = para(part, align=columns[c].get('align', 'left'))
            before_strong = r + 1 in (e.get('strong') or ())  # both programs draw the line two rows share from the upper one
            under = 'p1' if before_strong else None if r == len(rows) - 1 and not e.get('close') else 'hair'
            fill_cell(r + head, c, spec, under, 1.0 if before_strong else 0.75, 'p1' if strong else None)
    return frame


# ---- charts ------------------------------------------------------------------------------------------------------------

def _place_plot(chart, x, y, w, h):
    """Fix the plot area (fractions of the chart's frame), so that what is drawn beside or under a chart lines up with it."""
    area = chart._chartSpace.chart.plotArea
    layout = area.find(qn('c:layout'))
    if layout is None:
        layout = etree.Element(qn('c:layout'))
        area.insert(0, layout)
    for child in list(layout):
        layout.remove(child)
    manual = etree.SubElement(layout, qn('c:manualLayout'))
    etree.SubElement(manual, qn('c:layoutTarget'), val='inner')
    for tag, value in (('xMode', 'edge'), ('yMode', 'edge'), ('x', x), ('y', y), ('w', w), ('h', h)):
        etree.SubElement(manual, qn(f'c:{tag}'), val=str(value))


def _point_fill(point, colour):
    point.format.fill.solid()
    point.format.fill.fore_color.rgb = colour
    point.format.line.fill.background()


KINDS = {'waterfall': XL_CHART_TYPE.COLUMN_STACKED, 'column': XL_CHART_TYPE.COLUMN_CLUSTERED, 'bar': XL_CHART_TYPE.BAR_CLUSTERED, 'stack': XL_CHART_TYPE.COLUMN_STACKED,
         'stackbar': XL_CHART_TYPE.BAR_STACKED, 'range': XL_CHART_TYPE.BAR_STACKED}


def _graph(slide, e, t):
    """kind: column, bar, stack (columns) and stackbar of shares, range (a bar from a low to a high value). series:
    [{'name', 'values', 'fill' (one colour or one per point), 'labels' (False for none, or one text per point)}]."""
    kind, categories, series = e['kind'], list(e['categories']), [dict(s) for s in e['series']]
    flat = kind in ('bar', 'stackbar', 'range')
    data = CategoryChartData(number_format=e.get('format', 'General'))
    data.categories = categories
    for s in series:
        data.add_series(s['name'], s['values'])
    # PowerPoint keeps a chart's plot a little inside its frame even when it is told to fill it. A chart with a set plot gets a
    # wider, transparent frame, so its bars start and stand exactly on the lines the composition draws.
    x, y, w, h, plot_box, pad = e['x'], e['y'], e['w'], e['h'], e.get('plot'), 0.12
    if plot_box:
        px, py, pw, ph = plot_box
        plot_box = ((px * w + pad) / (w + 2 * pad), (py * h + pad) / (h + 2 * pad), pw * w / (w + 2 * pad), ph * h / (h + 2 * pad))
        x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
    chart = slide.shapes.add_chart(KINDS[kind], Inches(x), Inches(y), Inches(w), Inches(h), data).chart
    chart.has_legend = chart.has_title = False
    size = e.get('size', 10)
    chart.font.size, chart.font.name, chart.font.color.rgb = Pt(size), t['font'], _colour(t, 'ink')
    values, names = chart.value_axis, chart.category_axis
    values.has_major_gridlines, values.visible = False, False
    lowest = min([0, *(v for x in series for v in x['values'] if v is not None)])
    values.minimum_scale = e['low'] if 'low' in e else lowest * 1.15  # a loss hangs below the line, never cut off
    if e.get('top') is not None:
        values.maximum_scale = e['top']
    names.major_tick_mark, names.has_major_gridlines = XL_TICK_MARK.NONE, False
    names.tick_labels.font.size = Pt(size)
    names.tick_label_position = XL_TICK_LABEL_POSITION.LOW if not e.get('bare') else XL_TICK_LABEL_POSITION.NONE
    if flat:
        names.reverse_order = True
        names.format.line.fill.background()
    elif e.get('bare'):  # the composition draws its own base line and names
        names.format.line.fill.background()
    else:
        names.format.line.color.rgb = _colour(t, 'p3')
    plot = chart.plots[0]
    plot.gap_width = e.get('gap', 60)
    if kind in ('stack', 'stackbar', 'range', 'waterfall'):
        plot.overlap = 100
    elif len(series) > 1:
        plot.overlap = -10
    if plot_box:
        _place_plot(chart, *plot_box)
    for index, (s, drawn) in enumerate(zip(series, plot.series)):
        fills = s.get('fill', 'p1')
        fills = [fills] * len(categories) if isinstance(fills, str) or fills is None else list(fills)
        drawn.invert_if_negative = False
        if kind in ('range', 'waterfall') and index == 0:  # the invisible part that lifts a bar to where it starts
            drawn.format.fill.background()
            drawn.format.line.fill.background()
            continue
        for number, fill in enumerate(fills):
            _point_fill(drawn.points[number], _colour(t, fill))
        _keep_colour_below_zero(drawn)
        for number, fill in enumerate(fills):
            if kind in ('stack', 'stackbar'):  # a white edge keeps the parts apart
                drawn.points[number].format.line.color.rgb = _colour(t, 'paper')
                drawn.points[number].format.line.width = Pt(1)
        labels = s.get('labels')
        if labels is False:
            continue
        inside = kind in ('stack', 'stackbar', 'range')
        for number, fill in enumerate(fills):
            if s['values'][number] is None or number in s.get('unlabelled', ()) or (isinstance(labels, (list, tuple)) and not labels[number]):
                continue
            label = drawn.points[number].data_label
            text = labels[number] if isinstance(labels, (list, tuple)) else None
            colour = _colour(t, on(fill, t) if inside else e.get('ink', 'ink'))
            if text is not None:
                frame = label.text_frame
                piece = frame.paragraphs[0].add_run()
                piece.text = text
                font = piece.font
            else:
                font = label.font
                shown = label._get_or_add_dLbl()
                for tag, on_ in (('c:showLegendKey', '0'), ('c:showVal', '1'), ('c:showCatName', '0'), ('c:showSerName', '0'),
                                 ('c:showPercent', '0'), ('c:showBubbleSize', '0')):
                    node = shown.find(qn(tag))
                    if node is not None:
                        node.set('val', on_)
            font.size, font.bold, font.name = Pt(e.get('labelSize', size)), True, t['font']
            font.color.rgb = colour
            label.position = XL_LABEL_POSITION.CENTER if inside else XL_LABEL_POSITION.OUTSIDE_END
            for body in label._dLbl.iter(qn('a:bodyPr')):  # a figure never breaks over two lines
                body.set('wrap', 'none')
    return chart


def picture_box(size, w, h, whole=True, focus=(0.5, 0.5)):
    """How a picture of this pixel size sits in a box without being stretched: (x, y, w, h) inside the box when it is shown
    whole (a pack, a logo), or the share cropped from (left, top, right, bottom) when it fills the box (a photo)."""
    ratio, room = size[0] / size[1], w / h
    if whole:
        shown_w, shown_h = (w, w / ratio) if ratio >= room else (h * ratio, h)
        return (w - shown_w) / 2, (h - shown_h) / 2, shown_w, shown_h
    if ratio >= room:
        kept = room / ratio
        left = min(max(0.0, focus[0] - kept / 2), 1 - kept)
        return left, 0, 1 - kept - left, 0
    kept = ratio / room
    top = min(max(0.0, focus[1] - kept / 2), 1 - kept)
    return 0, top, 0, 1 - kept - top


def picture_dpi(size, w, h, whole=True):
    """The resolution a picture prints at in its box."""
    if whole:
        return size[0] / picture_box(size, w, h)[2]
    left, _top, right, _bottom = picture_box(size, w, h, False)
    return size[0] * (1 - left - right) / w


def _photo(slide, e, t, pictures):
    """A picture in its own proportions: whole inside the box, or cropped to fill it."""
    data = (pictures or {}).get(e['picture'])
    if not data:
        return None
    with Image.open(io.BytesIO(data)) as image:
        size = image.size
    if e.get('whole'):
        x, y, w, h = picture_box(size, e['w'], e['h'])
        x = {'left': 0, 'right': e['w'] - w}.get(e.get('align'), x)
        return slide.shapes.add_picture(io.BytesIO(data), Inches(e['x'] + x), Inches(e['y'] + y), Inches(w), Inches(h))
    picture = slide.shapes.add_picture(io.BytesIO(data), Inches(e['x']), Inches(e['y']), Inches(e['w']), Inches(e['h']))
    picture.crop_left, picture.crop_top, picture.crop_right, picture.crop_bottom = picture_box(size, e['w'], e['h'], False, e.get('focus') or (0.5, 0.5))
    return picture


def draw(slide, element, t, pictures=None):
    role = element['role']
    if role == 'photo':
        shape = _photo(slide, element, t, pictures)
    else:
        shape = {'words': _words, 'free': _free, 'shape': _shape, 'line': _line, 'graph': _graph, 'grid': _grid}[role](slide, element, t)
    return shape




ROLES = ('words', 'shape', 'free', 'line', 'graph', 'grid', 'photo')
