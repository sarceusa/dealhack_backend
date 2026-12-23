"""The quality report and version record of a CIM (D88), written when the Principal Editor's review ends: what the version
was made from, the layout families it uses, the AI models with their cost, every check with its findings, and how the
source manifest came out. For the broker and the owner only; stored beside the version's PowerPoint and PDF."""
import html
from collections import Counter

from django.db.models import Count, Max, Min, Sum

from operations.models import AiCall, Job

from . import manifest
from .models import ReviewItem

CHECKS = (
    ('Layout geometry', 'Every element inside the safe area, none overlapping, every text measured with the slide font.'),
    ('Rendered pages', 'Text cut off or running past its box, empty and sparse pages, small type, page numbers, missing pictures '
                       'and charts, fonts, large empty areas, uneven appendix columns, chart labels too small to read.'),
    ('PowerPoint and PDF', 'The PDF shows every word of the PowerPoint, slide by slide.'),
    ('Financial figures', 'Financial pages match the approved review; no figure in the text that the company did not give; no '
                          'revenue, SDE, EBITDA or margin that contradicts the review.'),
    ('Text', "Placeholders, internal wording, repeated sentences, and the Principal Editor's read of every page against its facts."),
    ('Exhibits', 'Shares that add up, margins that agree with the approved gross profit, a source line under every chart, no chart shown twice '
                 'and no layout used on two pages running.'),
    ('Brand', "The brand's own notice, About text, contacts, logo, colours and font; no other brokerage named or drawn."),
    ('Private details', "The seller's email address and phone number are on no slide."),
    ('Interview', 'Every answer the buyers may read is in the appendix, whole.'),
    ('Pictures', 'Source and licence recorded, sharp enough, not shown twice, and looked at on the rendered pages.'),
)


def ai_usage(deal, since, until=None):
    """[{task, model, calls, failed, input, output, cached, cost}] of the deal's CIM calls from `since`, and the total cost."""
    calls = AiCall.objects.filter(deal=deal, created_at__gte=since, task_type__startswith='cim_')
    calls = calls | AiCall.objects.filter(deal=deal, created_at__gte=since, task_type='image_generate')
    if until:
        calls = calls.filter(created_at__lte=until)
    rows = calls.values('task_type', 'model__name').annotate(
        calls=Count('id'), input=Sum('input_tokens'), output=Sum('output_tokens'), cached=Sum('cached_tokens'),
        cost=Sum('cost_usd')).order_by('task_type', 'model__name')
    failed = Counter((c['task_type'], c['model__name']) for c in calls.filter(succeeded=False).values('task_type', 'model__name'))
    found = [{'task': r['task_type'], 'model': r['model__name'], 'calls': r['calls'],
              'failed': failed[(r['task_type'], r['model__name'])], 'input': r['input'] or 0, 'output': r['output'] or 0,
              'cached': r['cached'] or 0, 'cost': float(r['cost'] or 0)} for r in rows]
    return found, round(sum(r['cost'] for r in found), 4)


def _started(cim):
    """When the work on this version began: the writer run that made it (or the version it corrects), else its creation."""
    job = Job.objects.filter(deal=cim.deal, kind__in=('cim_write', 'cim_autodraft'), created_at__lte=cim.created_at) \
        .order_by('-created_at').first()
    earlier = cim.deal.cim_versions.filter(number=cim.number - 1).first()
    if job and (earlier is None or job.created_at > earlier.created_at or (cim.created_at - job.created_at).total_seconds() < 3600):
        return job.created_at
    return cim.created_at


def metadata(cim, rows=None):
    from .pptx_builder import RENDERER_VERSION

    started = _started(cim)
    usage, cost = ai_usage(cim.deal, started)
    findings = Counter((f.severity, f.status) for f in cim.review_items.filter(kind=ReviewItem.Kind.FINDING))
    last = Job.objects.filter(deal=cim.deal, kind__startswith='cim_', created_at__gte=started).aggregate(a=Min('started_at'), b=Max('finished_at'))
    seconds = round((last['b'] - last['a']).total_seconds()) if last['a'] and last['b'] else None
    return {'deal': cim.deal.code, 'company': cim.deal.company_name, 'brokerage': cim.deal.organization.name, 'version': cim.number,
            'renderer': RENDERER_VERSION, 'sourceHash': cim.source_hash, 'financialReview': cim.financial_review.version,
            'interviewVersion': cim.interview_version.number if cim.interview_version_id else None,
            'synthetic': cim.deal.is_synthetic, 'pages': len(cim.pages),
            'families': dict(Counter(p.get('design') or p.get('template') or p.get('layout') or 'text' for p in cim.pages)),
            'findings': {f'{severity} {status}': n for (severity, status), n in sorted(findings.items())},
            'ai': usage, 'aiCostUsd': cost, 'seconds': seconds,
            **({'sources': manifest.summary(rows)['counts']} if rows is not None else {})}


def _table(head, rows):
    cell = lambda tag, v: f'<{tag}>{html.escape(str(v))}</{tag}>'  # noqa: E731
    return ('<table><tr>' + ''.join(cell('th', h) for h in head) + '</tr>'
            + ''.join('<tr>' + ''.join(cell('td', v) for v in row) + '</tr>' for row in rows) + '</table>')


def to_html(cim, meta, rows):
    findings = list(cim.review_items.filter(kind=ReviewItem.Kind.FINDING).order_by('severity', 'page_number'))
    open_critical = any(f.severity == 'critical' and f.status == 'open' for f in findings)
    open_major = any(f.severity == 'major' and f.status == 'open' for f in findings)
    result = ('Needs manual review: open Critical findings block approval.' if open_critical else
              'Open Major findings: fix or waive them before approval.' if open_major else 'No finding blocks approval.')
    unsupported = manifest.summary(rows)['unsupported']
    parts = [
        f"<h1>{html.escape(meta['company'])} CIM, version {meta['version']}</h1>",
        '<p class="note">Internal quality report. Not for buyers.</p>', f'<p class="result">{html.escape(result)}</p>',
        '<h2>This version</h2>',
        _table(('What', 'Value'), [('Brokerage', meta['brokerage']), ('Pages', meta['pages']), ('Renderer', meta['renderer']),
                                   ('Approved financial review', f"version {meta['financialReview']}"),
                                   ('Interview', f"version {meta['interviewVersion']}"),
                                   ('Synthetic demonstration', 'yes' if meta['synthetic'] else 'no'),
                                   ('Production time', f"{meta['seconds'] // 60} min {meta['seconds'] % 60} s" if meta['seconds'] else 'not recorded'),
                                   ('Source hash', meta['sourceHash'])]),
        '<h2>Page layouts</h2>', _table(('Layout', 'Pages'), sorted(meta['families'].items(), key=lambda i: -i[1])),
        '<h2>Checks</h2>', _table(('Check', 'What it covers'), CHECKS),
        '<h2>Findings</h2>',
        _table(('Severity', 'Page', 'Status', 'Finding'), [(f.severity, f.page_number or '', f.status, f.message) for f in findings])
        if findings else '<p>No findings.</p>',
        '<h2>Sources</h2>', _table(('Status', 'Statements'), sorted(meta.get('sources', {}).items())),
        ('<p>Statements without a matching source:</p>' + _table(('Page', 'Element', 'Statement'),
                                                                   [(r['page'], r['element'], r['claim']) for r in unsupported]))
        if unsupported else '<p>Every statement has a source in the manifest.</p>',
        '<h2>AI use</h2>',
        _table(('Task', 'Model', 'Calls', 'Refused', 'Tokens in', 'Tokens out', 'Reused', 'Cost (USD)'),
               [(r['task'], r['model'], r['calls'], r['failed'], r['input'], r['output'], r['cached'], f"{r['cost']:.4f}") for r in meta['ai']])
        + f"<p>Total: ${meta['aiCostUsd']:.4f}</p>" if meta['ai'] else '<p>No AI calls.</p>',
    ]
    style = ('body{font:14px/1.5 Calibri,Arial,sans-serif;max-width:960px;margin:32px auto;color:#1d2433}h1{font-size:24px}'
             'h2{font-size:17px;margin-top:28px}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;'
             'border-bottom:1px solid #e3e6ea;vertical-align:top;white-space:pre-line}.note{color:#6b7385}.result{font-weight:bold}')
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>CIM quality report</title><style>{style}</style></head>'
            f'<body>{"".join(parts)}</body></html>').encode()


def write(cim):
    """Store the version's source manifest (CSV and JSON) and quality report, and record the version's metadata."""
    from deals.storage import store_bytes

    deal, rows = cim.deal, manifest.build(cim.deal, cim)
    meta = metadata(cim, rows)
    name = f'{deal.code}_CIM_v{cim.number}'
    files = {'sources': store_bytes(deal, manifest.to_csv(rows), f'{name}_sources.csv', 'cim_sources', 'text/csv'),
             'sourcesJson': store_bytes(deal, manifest.to_json(rows), f'{name}_sources.json', 'cim_sources', 'application/json'),
             'report': store_bytes(deal, to_html(cim, meta, rows), f'{name}_quality_report.html', 'cim_report', 'text/html')}
    return {'files': {k: str(f.id) for k, f in files.items()}, 'meta': meta}
