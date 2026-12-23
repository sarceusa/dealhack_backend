"""The exhibits of renderer j1 (D90): each turns figures into the elements (collateral.drawing) of one analytical exhibit in
a given box. An exhibit carries its own heading, unit and source line, so a figure is never shown without saying what it
measures, for when, and on whose word.

An exhibit draws; it does not calculate or choose. The figures come from the approved financial review or from the seller's
answers (checked before they get here), and anything worked out from them says so in its source line."""
import json
import re
from functools import lru_cache
from pathlib import Path

from . import measure
from .drawing import BODY, LABEL, NOTE, TABLE, box, height_of, para, plain, run, words

HEAD = 0.4  # the heading's band, its rule included
SOURCE = 0.2
SOURCE_SIZE = NOTE
CELL_PAD = 0.12


def heading(name, x, y, w, title, unit=''):
    """The exhibit's title with its unit and period in grey, over a rule in the primary colour."""
    parts = [run(title, 12.5, 'p1', True)]
    if unit:
        parts.append(run(f'   {unit}', NOTE, 'grey'))
    return [words(f'{name} heading', x, y, w, 0.26, para(*parts)),
            box(f'{name} heading rule', 'line', x, y + 0.3, w, 0, colour='p1', weight=1.0)]


def source(name, x, y, w, text):
    return [words(f'{name} source', x, y, w, SOURCE, para(run(text, SOURCE_SIZE, 'grey')), anchor='bottom')] if text else []


def framed(name, x, y, w, h, title, unit='', note=''):
    """(elements, inner box) of an exhibit's frame: its heading on top, its source at the foot."""
    foot = height_of([para(run(note, SOURCE_SIZE))], w) + 0.04 if note else 0
    elements = heading(name, x, y, w, title, unit)
    if note:
        elements.append(words(f'{name} source', x, y + h - foot, w, foot, para(run(note, SOURCE_SIZE, 'grey')), anchor='bottom'))
    return elements, (x, y + HEAD, w, h - HEAD - foot - (0.04 if note else 0))


def cell_text(cell):
    return plain(cell) if isinstance(cell, dict) and 'runs' in cell else cell['text'] if isinstance(cell, dict) else str(cell)


def row_heights(columns, rows, size, least=0.0, inset=False):
    """What each row needs at this size (cells wrap at their real width)."""
    needs = []
    for row in rows:
        need = least
        for column, cell in zip(columns, row):
            paras = [cell] if isinstance(cell, dict) and 'runs' in cell else [para(cell if isinstance(cell, dict) else run(cell, size))]
            need = max(need, height_of(paras, column['w'] - (0.14 if inset else 0.1)) + CELL_PAD)
        needs.append(need)
    return needs


def table(name, x, y, w, h, columns, rows, sizes=(12, TABLE, LABEL), head=True, most=0.6, **options):
    """A native table that fits its box: the largest text that does, the rows then spread evenly up to `most` inches."""
    share = sum(c['w'] for c in columns)
    columns = [{**c, 'w': c['w'] / share * w} for c in columns]
    head_h = 0.32 if head else 0
    for size in sizes:
        needs = row_heights(columns, rows, size, inset=options.get('inset', False))
        if head_h + sum(needs) <= h:
            break
    spare = h - head_h - sum(needs)
    if spare > 0:
        needs = [min(most, n + spare / len(needs)) if n < most else n for n in needs]
    heights = ([head_h] if head else []) + needs
    return box(f'{name} table', 'grid', x, y, w, sum(heights), columns=columns, rows=rows, heights=heights, size=size, head=head,
               over=round(max(0.0, -spare), 3), headSize=NOTE, text='\n'.join(' | '.join(cell_text(c) for c in row) for row in rows), **options)


def columns_with_strip(name, x, y, w, h, periods, values, fmt, strip, marker=None, fills=None, label_w=1.25, row_h=0.3, size=LABEL):
    """Columns by period with rows of figures lined up under them (margins, earnings), like a bank's performance page: the
    size and the quality of the growth are read down one line. `marker`: (from, to, text) draws the growth between two
    columns."""
    label_w = min(w * 0.32, max([label_w, *(measure.text_width(label, size, strong) + 0.12 for label, _cells, strong in strip)]))
    strip_h = row_h * len(strip)
    plot_h = h - strip_h - 0.34  # the periods' names sit between the columns and the strip
    chart_x, chart_w = x + label_w, w - label_w
    top = max(values) * 1.2
    if marker:  # room over the columns for the growth marker, however low the plot is
        top = max(top, max(values) / max(0.4, 1 - 0.74 / plot_h))
    fills = fills or ['p2'] * (len(values) - 1) + ['p1']
    elements = [box(f'{name} chart', 'graph', chart_x, y, chart_w, plot_h, kind='column', categories=periods, bare=True,
                    series=[{'name': 'Revenue', 'values': values, 'fill': fills}], format=fmt, gap=70, top=top,
                    plot=(0, 0, 1, 1), labelSize=13)]
    step = chart_w / len(periods)
    base = y + plot_h
    elements.append(box(f'{name} axis', 'line', chart_x, base, chart_w, 0, colour='p1', weight=1.0))
    for index, period in enumerate(periods):
        elements.append(words(f'{name} period {index + 1}', chart_x + index * step, base + 0.05, step, 0.22,
                              para(run(period, LABEL, 'p1', True), align='center')))
    if marker:
        first, last, text = marker
        reach = plot_h / top
        x1, x2 = chart_x + (first + 0.5) * step, chart_x + (last + 0.5) * step
        level = base - max(values[first], values[last]) * reach - 0.52
        start, end = base - values[first] * reach - 0.27, base - values[last] * reach - 0.27
        elements += [box(f'{name} marker start', 'line', x1, start, 0, level - start, colour='accent', weight=1.25),
                     box(f'{name} marker', 'line', x1, level, x2 - x1, 0, colour='accent', weight=1.25),
                     box(f'{name} marker end', 'line', x2, level, 0, end - level, colour='accent', weight=1.25, arrow=True)]
        pill = measure.text_width(text, 12, True) + 0.28
        elements.append(box(f'{name} marker figure', 'shape', (x1 + x2) / 2 - pill / 2, level - 0.14, pill, 0.28, form='pill',
                            fill='paper', edge='accent', weight=1.25, inset=0.05,
                            paras=[para(run(text, 12, 'accentText', True), align='center')], text=text))
    top_y = base + 0.34
    for number, (label, cells, strong) in enumerate(strip):
        row_y = top_y + number * row_h
        ink = 'p1' if strong else 'ink'
        elements.append(box(f'{name} strip rule {number + 1}', 'line', x, row_y, w, 0, colour='hair'))
        elements.append(words(f'{name} strip label {number + 1}', x, row_y, label_w, row_h,
                              para(run(label, size, 'p1' if strong else 'grey', strong)), anchor='middle'))
        for index, cell in enumerate(cells):
            elements.append(words(f'{name} strip {number + 1}.{index + 1}', chart_x + index * step, row_y, step, row_h,
                                  para(run(cell, size, ink, strong), align='center'), anchor='middle'))
    return elements


def ribbon(name, x, y, w, h, figures):
    """One line of headline figures on the page's single tinted band: value, then what it is and when."""
    elements = [box(f'{name} band', 'shape', x, y, w, h, fill='p5')]
    step = w / len(figures)
    for index, (value, label, note) in enumerate(figures):
        left = x + index * step
        if index:
            elements.append(box(f'{name} divider {index}', 'line', left, y + 0.16, 0, h - 0.32, colour='p3'))
        elements.append(words(f'{name} figure {index + 1}', left + 0.24, y, step - 0.3, h, para(run(value, 30, 'p1', True), leading=0.92),
                              para(run(label, BODY, 'ink', True), run(f'   {note}', NOTE, 'grey')), anchor='middle'))
    return elements


def value_chain(name, x, y, w, stages, band=0.44, body=0.95, gap=0.06):
    """Stages left to right: what happens, its figure and what the figure is."""
    step = (w - gap * (len(stages) - 1)) / len(stages)
    elements, figures = [], any(stage['value'] for stage in stages)  # without any figure the text starts at the top
    size = 12 if figures or max(height_of([para(run(s['label'], 12))], step - 0.24) for s in stages) <= body else 11
    for index, stage in enumerate(stages):
        left = x + index * (step + gap)
        elements.append(box(f'{name} stage {index + 1}', 'shape', left, y, step, band, form='step' if index == 0 else 'chevron',
                            point=0.3, fill='p1', inset=0.16 if index == 0 else 0.28,
                            paras=[para(run(stage['title'], 13, 'white', True))], text=stage['title']))
        elements.append(words(f'{name} stage figure {index + 1}', left + 0.06, y + band + 0.1, step - 0.24, body,
                              *([para(run(stage['value'], 24, 'p1', True), leading=0.95)] if figures else []), para(run(stage['label'], size))))
        if index:
            elements.append(box(f'{name} stage rule {index}', 'line', left - gap / 2 - 0.03, y + band + 0.16, 0, body - 0.12, colour='hair'))
    return elements


def figure_text(value, fmt):
    """About how a number format prints a value: its literal text and its digits."""
    literal = ''.join(re.findall(r'"([^"]*)"', fmt))
    places = len((re.search(r'0\.(0+)', fmt) or [None, ''])[1])
    return literal + f'{value:,.{places}f}'


def ranked_bars(name, x, y, w, h, items, fmt='0"%"', gap=45, label_share=0.3, top=None, size=LABEL, low=0):
    """Horizontal bars in order: [(label, value, colour)]."""
    values = [value for _label, value, _colour in items]
    if not top:  # room for the longest figure behind the longest bar
        track, figure = w * (1 - label_share), 0.09 * max(len(figure_text(v, fmt)) for v in values) + 0.12
        top = max(values) * max(1.22, track / max(track - figure, track * 0.4))
    return [box(f'{name} chart', 'graph', x, y, w, h, kind='bar', categories=[i[0] for i in items], format=fmt, gap=gap, size=size,
                series=[{'name': 'Value', 'values': values, 'fill': [i[2] for i in items]}], top=top, low=low, labelSize=12,
                plot=(label_share, 0.0, 1 - label_share, 1.0))]


def split_bar(name, x, y, w, parts, h=0.36, size=LABEL):
    """One bar split into its parts, each labelled under it: [(label, share, colour)]."""
    frame = max(h, 1.0)  # a chart only a sliver high gets distorted type in LibreOffice: the plot sits in a taller, empty frame
    elements = [box(f'{name} chart', 'graph', x, y - (frame - h) / 2, w, frame, kind='stackbar', categories=['Share'], bare=True, format='0"%"',
                    gap=0, top=100, series=[{'name': label, 'values': [share], 'fill': colour} for label, share, colour in parts],
                    plot=(0, (frame - h) / 2 / frame, 1, h / frame), labelSize=12)]
    left = x
    for index, (label, share, _colour) in enumerate(parts, start=1):
        part_w = w * share / 100
        elements.append(words(f'{name} part {index}', left, y + h + 0.04, max(part_w, 0.9), 0.22, para(run(label, size, 'grey'))))
        left += part_w
    return elements


def range_bars(name, x, y, w, h, items, unit, top, label_share=0.36):
    """Ranges on one scale: [(label, low, high, colour, text)]. A single value is a bar from zero."""
    return [box(f'{name} chart', 'graph', x, y, w, h, kind='range', categories=[i[0] for i in items], top=top, gap=50, size=LABEL, labelSize=12,
                series=[{'name': f'From ({unit})', 'values': [i[1] for i in items], 'labels': False},
                        {'name': f'Length ({unit})', 'values': [i[2] - i[1] for i in items], 'fill': [i[3] for i in items],
                         'labels': [i[4] for i in items]}],
                plot=(label_share, 0.0, 1 - label_share, 1.0))]


def footprint(name, x, y, w, h, sites):
    """Sites side by side with their floor areas drawn to one scale: [(area, area text, place, colour)]."""
    gap = 0.12
    total = sum(s[0] for s in sites)
    elements, left = [], x
    for index, (area, text, place, colour) in enumerate(sites, start=1):
        site_w = (w - gap * (len(sites) - 1)) * area / total
        ink = 'white' if colour in ('p1', 'p2') else 'p1'
        elements.append(box(f'{name} site {index}', 'shape', left, y, site_w, h, fill=colour, inset=0.14,
                            paras=[para(run(text, 20 if site_w > 2 else 15, ink, True)), para(run('sq ft', LABEL, ink))], text=f'{text} sq ft'))
        elements.append(words(f'{name} place {index}', left, y + h + 0.05, max(site_w, 1.3), 0.22, para(run(place, LABEL, 'ink', True))))
        left += site_w + gap
    return elements


THIN = 0.15  # inches: a part lower than this cannot hold its figure


def shares_by_period(name, x, y, w, h, periods, parts):
    """100% columns by period (what each dollar of revenue became), with the parts named at the right of the last column:
    [(label, values, colour)] from the bottom up."""
    legend_w = 1.4
    chart_w, plot_h = w - legend_w, h - 0.28
    elements = [box(f'{name} chart', 'graph', x, y, chart_w, plot_h, kind='stack', categories=periods, bare=True, format='0"%"', gap=45, top=100,
                    series=[{'name': label, 'values': values, 'fill': colour, 'unlabelled': [i for i, v in enumerate(values) if v / 100 * plot_h < THIN]} for label, values, colour in parts],
                    plot=(0, 0, 1, 1), labelSize=12)]
    step = chart_w / len(periods)
    for index, period in enumerate(periods):
        elements.append(words(f'{name} period {index + 1}', x + index * step, y + h - 0.23, step, 0.22,
                              para(run(period, LABEL, 'p1', True), align='center')))
    floor = 0
    for index, (label, values, _colour) in enumerate(parts, start=1):
        middle = floor + values[-1] / 2
        label += f' {values[-1]:g}%' if values[-1] / 100 * plot_h < THIN else ''  # too thin for its figure: the name carries it
        elements.append(words(f'{name} part {index}', x + chart_w, y + plot_h * (1 - middle / 100) - 0.2, legend_w, 0.4,
                              para(run(label, LABEL, 'ink', index == len(parts))), anchor='middle'))
        floor += values[-1]
    return elements


# ---- where, how much and in what order -----------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _states():
    """The outlines of the 48 states and DC (Natural Earth, public domain), equal-area, in a box one unit wide."""
    return json.loads((Path(__file__).parent / 'us_states.json').read_text(encoding='utf-8'))


def us_map(name, x, y, w, h, sites):
    """The states with a site marked, each with its place and what stands there: [{'state', 'label', 'figure', 'colour'}].
    A state is marked, not a point in it: an answer names a town, not where in the state it is."""
    data = _states()
    map_w = min(w, h / data['height'])
    map_h = map_w * data['height']
    left, top = x + (w - map_w) / 2, y + (h - map_h) / 2
    marked, elements = {s['state']: s for s in sites if s.get('state')}, []
    for code, rings in data['states'].items():
        for number, ring in enumerate(rings, start=1):
            xs, ys = [p[0] for p in ring], [p[1] for p in ring]
            x0, y0, ring_w, ring_h = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
            if ring_w * map_w < 0.02 or ring_h * map_w < 0.02:
                continue
            elements.append(box(f'{name} {code} {number}', 'free', left + x0 * map_w, top + y0 * map_w, ring_w * map_w, ring_h * map_w,
                                points=[((px - x0) / ring_w, (py - y0) / ring_h) for px, py in ring], fill=marked[code]['colour'] if code in marked else 'p4', edge='paper'))
    for index, site in enumerate(s for s in sites if s.get('state') in data['states']):
        rings = data['states'][site['state']]
        ring = max(rings, key=len)
        cx = left + (min(p[0] for p in ring) + max(p[0] for p in ring)) / 2 * map_w
        cy = top + (min(p[1] for p in ring) + max(p[1] for p in ring)) / 2 * map_w
        label_w = 1.75
        lx = min(max(cx - label_w / 2, x), x + w - label_w)
        below = cy < y + h * 0.55
        ly = cy + 0.28 if below else cy - 0.72
        elements += [box(f'{name} plate {index + 1}', 'shape', lx, ly, label_w, 0.44, fill='paper', edge='p3', weight=0.75, inset=0.07,
                         paras=[para(run(site['figure'], LABEL, 'p1', True)), para(run(site['label'], NOTE, 'ink'))], text=f"{site['figure']} {site['label']}"),
                     box(f'{name} pin {index + 1}', 'line', cx, ly if below else ly + 0.44, 0, cy - ly if below else cy - ly - 0.44, colour='accent', weight=1.5)]
    return elements


def _band(name, x0, y0, h0, x1, y1, h1, fill, steps=14):
    """A flow band between two nodes: as high as its share at either end."""
    top, height = min(y0, y1), max(y0 + h0, y1 + h1) - min(y0, y1)
    upper, lower = [], []
    for step in range(steps + 1):
        u = step / steps
        ease = u * u * (3 - 2 * u)
        a, b = y0 + (y1 - y0) * ease, y0 + h0 + (y1 + h1 - y0 - h0) * ease
        upper.append((u, (a - top) / height))
        lower.append((u, (b - top) / height))
    return box(name, 'free', x0, top, x1 - x0, height, points=upper + lower[::-1], fill=fill)


def legend(name, x, y, w, items, sizes=(LABEL, NOTE)):
    """(elements, height) of a chart's key: a square and a name each, a name never broken from its square, on as many lines as
    they need. The squares are shapes, so no font has to have one."""
    for size in sizes:
        lines, left = [[]], 0.0
        for label, colour in items:
            wide = measure.text_width(label, size) + 0.2
            if lines[-1] and left + wide > w:
                lines.append([])
                left = 0.0
            lines[-1].append((left, label, colour, wide))
            left += wide + 0.22
        if len(lines) == 1:
            break
    step, found = size / 72 * 1.35, []
    for row, line in enumerate(lines):
        for left, label, colour, wide in line:
            n = len(found) // 2 + 1
            found += [box(f'{name} key {n}', 'shape', x + left, y + row * step + step / 2 - 0.05, 0.1, 0.1, fill=colour),
                      words(f'{name} legend {n}', x + left + 0.16, y + row * step, wide, step, para(run(label, size, 'grey')), anchor='middle')]
    return found, step * len(lines)


def flow(name, x, y, w, h, sources, middle, targets, gap=0.1):
    """Where things come from, what happens to them and where they go, with every band drawn to its share: sources and targets
    are [(label, share, node colour, band colour)], middle (title, text)."""
    node, label_w, mid_w = 0.2, 2.35, 3.0
    left, right = x + label_w, x + w - label_w
    mx = (left + right) / 2 - mid_w / 2
    elements = []

    def side(parts, node_x, inner_x, to_x, label_x, align, end):
        tops = []
        usable = h - gap * (len(parts) - 1)
        ny, my, free = y, y, y - 0.1
        for index, (label, share, colour, band) in enumerate(parts, start=1):
            nh, mh = max(0.12, usable * share / 100), h * share / 100
            if end == 'in':
                elements.append(_band(f'{name} {end} band {index}', inner_x, ny, nh, to_x, my, mh, band))
            else:
                elements.append(_band(f'{name} {end} band {index}', to_x, my, mh, inner_x, ny, nh, band))
            elements.append(box(f'{name} {end} node {index}', 'shape', node_x, ny, node, nh, fill=colour))
            text = [para(run(f'{share:g}%', 17, 'p1', True), align=align, leading=0.9), para(run(label, LABEL), align=align, leading=0.95)]
            need = height_of(text, label_w - 0.12)
            tops.append([label_x, ny + nh / 2 - need / 2, need, text, index])
            ny += nh + gap
            my += mh
        # labels keep off each other: down from the top, then back up from the foot
        for spot in tops:
            spot[1] = max(spot[1], free)
            free = spot[1] + spot[2] + 0.09
        limit = y + h + 0.12
        for spot in reversed(tops):
            spot[1] = min(spot[1], limit - spot[2])
            limit = spot[1] - 0.09
        for label_x, label_y, need, text, index in tops:
            elements.append(words(f'{name} {end} label {index}', label_x, label_y, label_w - 0.12, need, *text))
    side(sources, left, left + node, mx, x, 'right', 'in')
    side(targets, right - node, right - node, mx + mid_w, right + 0.12, 'left', 'out')
    title, text = middle
    elements.append(box(f'{name} middle', 'shape', mx, y, mid_w, h, fill='p1', inset=0.2, anchor='middle',
                        paras=[para(run(title, 16, 'white', True), after=4)] + [para(run(t, 12, 'white'), after=2) for t in text], text='\n'.join([title, *text])))
    return elements


def mosaic(name, x, y, w, h, items, gap=0.05):
    """Areas drawn to their shares, the largest first (a squarified treemap): [(label, share, colour)]."""
    rest = sorted(items, key=lambda i: -i[1])
    total, elements = sum(i[1] for i in rest), []
    scale = w * h / total

    def worst(row, side):
        area = sum(i[1] for i in row) * scale
        return max(max((side * side * i[1] * scale) / (area * area), (area * area) / (side * side * i[1] * scale)) for i in row)
    number = 0
    while rest:
        side, row = min(w, h), [rest.pop(0)]
        while rest and worst(row + [rest[0]], side) <= worst(row, side):
            row.append(rest.pop(0))
        area = sum(i[1] for i in row) * scale
        depth, along = area / side, 0.0
        for label, share, colour in row:
            length = share * scale / depth
            bx, by, bw, bh = (x, y + along, depth, length) if w >= h else (x + along, y, length, depth)
            number += 1
            ink = 'white' if colour in ('p1', 'p2') else 'p1'
            size = 24 if min(bw, bh) > 1.2 else 16 if min(bw, bh) > 0.75 else 13
            paras = [para(run(f'{share:g}%', size, ink, True), leading=0.95), para(run(label, 12 if bw > 1.2 else NOTE, ink))]
            if height_of(paras, bw - gap - 0.2) > bh - gap - 0.08:
                paras = [para(run(f'{label} {share:g}%', NOTE, ink, True))]
            elements.append(box(f'{name} area {number}', 'shape', bx, by, bw - gap, bh - gap, fill=colour, inset=0.12, anchor='middle', paras=paras, text=f'{label} {share:g}%'))
            along += length
        if w >= h:
            x, w = x + depth, w - depth
        else:
            y, h = y + depth, h - depth
    return elements


def waterfall_parts(steps):
    """[(unseen, above, below, start, end)] of each column: what lifts it to where it starts (never drawn), its part above zero
    and its part below. A chart stacks what is above zero and what is below it apart, so a step that crosses zero has both."""
    found, level = [], 0.0
    for step in steps:
        start = 0.0 if step.get('total') else level
        end = step['value'] if step.get('total') else level + step['value']
        low, high = min(start, end), max(start, end)
        unseen = low if low > 0 else high if high < 0 else 0.0
        found.append((unseen, max(high, 0) - max(low, 0), min(low, 0) - min(high, 0), start, end))
        level = end
    return found


def waterfall(name, x, y, w, h, steps, fmt, labels, size=LABEL):
    """How one figure becomes another: [{'label', 'value', 'total'}], above and below zero. A native stacked column whose lower
    part is invisible; the names under the columns are the composition's, so they can take two lines."""
    names_h = max([0.5, *(height_of([para(run(s['label'], size, bold=bool(s.get('total'))))], w / len(steps) - 0.1) + 0.1 for s in steps)])
    parts = waterfall_parts(steps)
    fills = ['p1' if s.get('total') else 'accent' if s['value'] >= 0 else 'p3' for s in steps]
    highest, lowest = max(0, *(max(p[3], p[4]) for p in parts)), min(0, *(min(p[3], p[4]) for p in parts))
    span = (highest - lowest) or 1
    top, low = highest + span * 0.14, lowest - (span * 0.14 if lowest < 0 else 0)
    plot_h = h - names_h
    at = lambda value: y + plot_h * (top - value) / (top - low)  # noqa: E731
    series = [{'name': 'Start', 'values': [p[0] for p in parts], 'labels': False}, {'name': 'Amount', 'values': [p[1] for p in parts], 'fill': fills, 'labels': False}]
    if lowest < 0:
        series.append({'name': 'Amount below zero', 'values': [p[2] for p in parts], 'fill': fills, 'labels': False})
    elements = [box(f'{name} chart', 'graph', x, y, w, plot_h, kind='waterfall', categories=[s['label'] for s in steps], bare=True, format=fmt, top=top, low=low, gap=45, size=size, series=series, plot=(0, 0, 1, 1)),
                box(f'{name} base', 'line', x, at(0), w, 0, colour='p1', weight=1.0)]
    column = w / len(steps)
    bar = column / 1.45
    for index, (step, label, (_unseen, _above, _below, start, end)) in enumerate(zip(steps, labels, parts)):
        under = max(start, end) <= 0 and min(start, end) < 0  # a column that hangs below zero has its figure under it
        edge = at(min(start, end)) + 0.04 if under else at(max(start, end)) - 0.32
        elements.append(words(f'{name} value {index + 1}', x + index * column, edge, column, 0.28, para(run(label, 15, 'p1', True), align='center'), anchor='top' if under else 'bottom'))
        elements.append(words(f'{name} name {index + 1}', x + index * column + 0.05, y + plot_h + 0.06, column - 0.1, names_h - 0.06, para(run(step['label'], size, 'p1', bool(step.get('total'))), align='center')))
        if index < len(steps) - 1:  # the level carries over to the next column
            elements.append(box(f'{name} level {index + 1}', 'line', x + index * column + (column + bar) / 2, at(end), column - bar, 0, colour='p2', weight=0.75, dash=True))
    return elements


def table_bars(name, grid, column, values, top, fills, texts=None, bar_h=0.2, text_w=0.62):
    """Bars with their value drawn over one column of a table, so a figure is read and compared at once. A value below zero is
    drawn to the left of the column's zero line."""
    x = grid['x'] + sum(c['w'] for c in grid['columns'][:column]) + 0.1
    room = grid['columns'][column]['w'] - 0.2
    low = min([0, *values])
    span = top - low
    unit = (room - text_w * (2 if low < 0 else 1)) / span
    zero = x + (text_w if low < 0 else 0) - low * unit
    y, found = grid['y'] + (grid['heights'][0] if grid['head'] else 0), []
    for index, (value, height) in enumerate(zip(values, grid['heights'][1 if grid['head'] else 0:])):
        fill = fills[index] if isinstance(fills, (list, tuple)) else fills
        left, width = (zero, value * unit) if value >= 0 else (zero + value * unit, -value * unit)
        text = texts[index] if texts else f'{value:g}%'
        found.append(box(f'{name} bar {index + 1}', 'shape', left, y + (height - bar_h) / 2, max(width, 0.02), bar_h, fill=fill))
        if value >= 0:
            found.append(words(f'{name} figure {index + 1}', left + max(width, 0.02) + 0.06, y, text_w, height, para(run(text, 12, 'ink', True)), anchor='middle'))
        else:
            found.append(words(f'{name} figure {index + 1}', left - text_w - 0.06, y, text_w, height, para(run(text, 12, 'ink', True), align='right'), anchor='middle'))
        y += height
    return found
