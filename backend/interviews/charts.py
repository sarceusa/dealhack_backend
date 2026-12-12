"""The charts of the interview's chart blocks: the numbers in a table's cells, and a picture of the chart for Word.

A chart block is a table (JSON rows under its columns) plus settings['chartType']. The first column names the
categories (years, products); every other column with at least one number is a series. A pie shows the positive
values of the first series. Mirrored in legacy_react_client/src/lib/chartData.js: number_cases.json is checked on
both sides, so the page and the Word file draw the same values.

The picture follows the reference data-visualization palette and mark specs: series colours in a fixed order,
hairline grid, thin bars with a rounded data end, 2px lines with ringed markers, a legend for two or more series,
text in the ink colours (never a series colour)."""
import io
import json
import math
import re

from .blocks import CHART_TYPES

NUMBER = re.compile(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+')
SCALES = {'%': 1, 'k': 1e3, 'm': 1e6, 'b': 1e9}
CURRENCY = '$€£'
MINUS = ('-', '−')
MAX_SLICES = 8  # a pie folds its smallest slices into "Other" beyond this
MAX_MARKERS = 8  # a line marks its points only when there are this many or fewer

PALETTE = ('#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647')
SURFACE, INK, INK_2, GRID, AXIS = '#ffffff', '#191919', '#666666', '#e7e7e7', '#c2c2c2'
# inches: the picture in the Word file's chart block (full width, centred); lib/chartData.js uses the same size
CHART_WIDTH, CHART_HEIGHT = 6.0, 3.2
DPI, SS = 220, 2  # drawn at twice the size, then reduced: smooth edges


def parse_number(text):
    """A cell as a number ('$1,200' -> 1200, '12%' -> 12, '1.2M' -> 1200000, '(5,000)' -> -5000), or None."""
    s = str(text if text is not None else '').strip()
    if not s:
        return None
    negative = False
    if s.startswith('(') and s.endswith(')'):
        negative, s = True, s[1:-1].strip()
    if s[:1] in MINUS:
        negative, s = not negative, s[1:].strip()
    if s[:1] and s[0] in CURRENCY:
        s = s[1:].strip()
        if s[:1] in MINUS:
            negative, s = not negative, s[1:].strip()
    scale = SCALES.get(s[-1:].lower())
    if scale:
        s = s[:-1].strip()
    if not NUMBER.fullmatch(s):
        return None
    value = float(s.replace(',', '')) * (scale or 1)
    return -value if negative else value


def chart_type_of(question):
    chart_type = (question.settings or {}).get('chartType')
    return chart_type if chart_type in CHART_TYPES else 'bar'


def chart_model(columns, rows, chart_type='bar'):
    """{'type': 'bar'|'line', 'categories': [...], 'series': [{'name', 'values'}]} or {'type': 'pie', 'name',
    'slices': [{'label', 'value'}]}; None when there is nothing to draw."""
    chart_type = chart_type if chart_type in CHART_TYPES else 'bar'
    width = len(columns or [])
    rows = [[str(c if c is not None else '').strip() for c in (list(r) + [''] * width)[:width]]
            for r in rows or [] if isinstance(r, list)]
    if width < 2 or not rows:
        return None
    categories = [r[0] for r in rows]
    series = []
    for index in range(1, width):
        values = [parse_number(r[index]) for r in rows]
        if any(v is not None for v in values):
            series.append({'name': str(columns[index]), 'values': values})
    if not series:
        return None
    if chart_type != 'pie':
        return {'type': chart_type, 'categories': categories, 'series': series}
    slices = [{'label': c, 'value': v} for c, v in zip(categories, series[0]['values']) if v is not None and v > 0]
    if not slices:
        return None
    if len(slices) > MAX_SLICES:
        ranked = sorted(range(len(slices)), key=lambda i: -slices[i]['value'])
        kept = set(ranked[:MAX_SLICES - 1])
        other = sum(s['value'] for i, s in enumerate(slices) if i not in kept)
        slices = [s for i, s in enumerate(slices) if i in kept] + [{'label': 'Other', 'value': other}]
    return {'type': 'pie', 'name': series[0]['name'], 'slices': slices}


def question_model(question):
    if question.kind != 'chart':
        return None
    try:
        rows = json.loads(question.answer or '[]')
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    return chart_model(question.columns or [], rows, chart_type_of(question))


def compact(value):
    """An axis label: 1200000 -> '1.2M', 350000 -> '350K', 12.5 -> '12.5'."""
    sign, value = ('-' if value < 0 else ''), abs(value)
    for limit, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if value >= limit:
            return f'{sign}{_trim(value / limit)}{suffix}'
    return f'{sign}{_trim(value)}'


def _trim(value):
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def nice_ticks(low, high, count=4):
    """Round axis values covering low..high, about `count` steps."""
    if high == low:
        low, high = (low - 1, high + 1) if low else (0, 1)
    raw = (high - low) / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    start, end = math.floor(low / step) * step, math.ceil(high / step) * step
    return [round(start + n * step, 9) for n in range(int(round((end - start) / step)) + 1)]


def chart_png(question):
    """PNG bytes of a chart block, CHART_WIDTH x CHART_HEIGHT inches at DPI; None when there is nothing to draw."""
    model = question_model(question)
    return _draw(model) if model else None


# ---- drawing ------------------------------------------------------------------------------------------------------

def _px(points):
    """Points (1/72 inch) as canvas pixels."""
    return points * DPI / 72 * SS


def _css(pixels):
    """Screen pixels (1/96 inch) as canvas pixels: the mark specs are given in screen pixels."""
    return pixels * DPI / 96 * SS


def _fit(draw, text, font, width):
    """The text, cut with an ellipsis to fit `width`."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + '…', font=font) > width:
        text = text[:-1]
    return text + '…' if text else ''


def _draw(model):
    from PIL import Image, ImageDraw, ImageFont

    size = (round(CHART_WIDTH * DPI) * SS, round(CHART_HEIGHT * DPI) * SS)
    image = Image.new('RGB', size, SURFACE)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=round(_px(7.5)))
    if model['type'] == 'pie':
        _pie(draw, model, size, font)
    else:
        _axes_chart(draw, model, size, font)
    image = image.resize((size[0] // SS, size[1] // SS), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, 'PNG', dpi=(DPI, DPI))
    return buffer.getvalue()


def _legend_row(draw, names, font, left, top, width):
    """Swatch + name for each series, left to right; names are shortened only when they do not all fit."""
    swatch, gap, space = _css(8), _css(6), _px(9)
    widths = [draw.textlength(name, font=font) for name in names]
    room = width - len(names) * (swatch + gap) - (len(names) - 1) * space
    longest = max(widths)
    while sum(min(w, longest) for w in widths) > room and longest > _px(12):
        longest -= _px(2)
    x = left
    for n, name in enumerate(names):
        draw.rectangle([x, top, x + swatch, top + swatch], fill=PALETTE[n % len(PALETTE)])
        text = _fit(draw, name, font, longest)
        draw.text((x + swatch + gap, top + swatch / 2), text, fill=INK, font=font, anchor='lm')
        x += swatch + gap + draw.textlength(text, font=font) + space


def _axes_chart(draw, model, size, font):
    width, height = size
    series, categories = model['series'][:len(PALETTE)], model['categories']
    pad = _px(3)
    top = pad
    if len(series) >= 2:
        _legend_row(draw, [s['name'] for s in series], font, pad, pad, width - 2 * pad)
        top += _px(12)
    values = [v for s in series for v in s['values'] if v is not None]
    low, high = min(values), max(values)
    if model['type'] == 'bar':  # bars start at zero
        low, high = min(low, 0), max(high, 0)
    ticks = nice_ticks(low, high)
    labels = [compact(t) for t in ticks]
    x0 = pad + max(draw.textlength(label, font=font) for label in labels) + _px(4)
    x1, y0, y1 = width - pad, top + _px(4), height - pad - _px(11)

    def y(value):
        return y1 - (value - ticks[0]) / (ticks[-1] - ticks[0]) * (y1 - y0)

    for tick, label in zip(ticks, labels):
        draw.line([(x0, y(tick)), (x1, y(tick))], fill=GRID, width=SS)
        draw.text((x0 - _px(3), y(tick)), label, fill=INK_2, font=font, anchor='rm')
    baseline = y(0) if ticks[0] <= 0 <= ticks[-1] and model['type'] == 'bar' else y1
    draw.line([(x0, baseline), (x1, baseline)], fill=AXIS, width=SS)

    band = (x1 - x0) / len(categories)
    widest = max(draw.textlength(c, font=font) for c in categories) if categories else 0
    every = max(1, math.ceil((widest + _px(4)) / band))
    for n, category in enumerate(categories):
        if n % every == 0:
            draw.text((x0 + band * (n + 0.5), y1 + _px(3)), _fit(draw, category, font, band * every - _px(2)),
                      fill=INK_2, font=font, anchor='mt')

    if model['type'] == 'bar':
        _bars(draw, series, band, x0, y)
    else:
        _lines(draw, series, band, x0, y, len(categories))


def _bars(draw, series, band, x0, y):
    gap, radius, thickest = _css(2), _css(4), _css(24)
    count = len(series)
    bar = min((band * 0.72 - gap * (count - 1)) / count, thickest)
    group = bar * count + gap * (count - 1)
    for n, item in enumerate(series):
        colour = PALETTE[n]
        for index, value in enumerate(item['values']):
            if value is None or value == 0:
                continue
            left = x0 + band * (index + 0.5) - group / 2 + n * (bar + gap)
            top, bottom = y(max(value, 0)), y(min(value, 0))
            if bottom - top < 1:
                continue
            up = value > 0
            draw.rounded_rectangle([left, top, left + bar, bottom], radius=min(radius, bar / 2, bottom - top),
                                   fill=colour, corners=(up, up, not up, not up))


def _lines(draw, series, band, x0, y, count):
    line, marker, ring = round(_css(2)), _css(4), _css(2)
    for n, item in enumerate(series):
        colour = PALETTE[n]
        points = [(x0 + band * (i + 0.5), y(v)) if v is not None else None for i, v in enumerate(item['values'])]
        run = []
        for point in points + [None]:
            if point is None:
                if len(run) > 1:
                    draw.line(run, fill=colour, width=line, joint='curve')
                run = []
            else:
                run.append(point)
        if count <= MAX_MARKERS:
            for point in points:
                if point is not None:
                    x, top = point
                    draw.ellipse([x - marker - ring, top - marker - ring, x + marker + ring, top + marker + ring], fill=SURFACE)
                    draw.ellipse([x - marker, top - marker, x + marker, top + marker], fill=colour)


def _pie(draw, model, size, font):
    width, height = size
    slices = model['slices']
    total = sum(s['value'] for s in slices)
    pad = _px(4)
    diameter = min(height - 2 * pad, width * 0.48)
    left, top = pad, (height - diameter) / 2
    box = [left, top, left + diameter, top + diameter]
    if len(slices) == 1:
        draw.ellipse(box, fill=PALETTE[0])
    else:
        start = -90.0
        for n, item in enumerate(slices):
            end = start + 360 * item['value'] / total
            draw.pieslice(box, start, end, fill=PALETTE[n], outline=SURFACE, width=round(_css(1)))
            start = end
    swatch, gap, row = _css(8), _css(6), _px(11)
    x = left + diameter + _px(8)
    y = height / 2 - row * len(slices) / 2
    for n, item in enumerate(slices):
        share = 100 * item['value'] / total
        share_text = '<1%' if share < 1 else f'{round(share)}%'
        mid = y + row * n + row / 2
        draw.rectangle([x, mid - swatch / 2, x + swatch, mid + swatch / 2], fill=PALETTE[n])
        share_width = draw.textlength(share_text, font=font)
        draw.text((width - pad, mid), share_text, fill=INK_2, font=font, anchor='rm')
        label = _fit(draw, item['label'] or f'Row {n + 1}', font, width - pad - share_width - _px(4) - (x + swatch + gap))
        draw.text((x + swatch + gap, mid), label, fill=INK, font=font, anchor='lm')


def describe(question):
    """Alt text for the chart picture: its type, caption and data, read from the rows printed beside it."""
    model = question_model(question)
    kind = chart_type_of(question)
    caption = (question.prompt or '').strip()
    if model is None:
        return f'{kind.capitalize()} chart' + (f': {caption}' if caption else '')
    names = model['name'] if kind == 'pie' else ', '.join(s['name'] for s in model['series'])
    return f'{kind.capitalize()} chart' + (f': {caption}' if caption else '') + f' ({names}; data in the rows below)'
