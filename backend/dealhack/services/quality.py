"""Release gates only; real visual rendering and human/editor review are required elsewhere."""
from django.core.exceptions import ValidationError

def enforce_publishable(cim):
    """Fail closed: a CIM version may not be approved with unverified, unrendered or defective content.

    Each entry of cim.pages is a dict; it needs 'render_file_id' once rendered and may list the
    deals.ResearchItem ids it relies on in 'research_item_ids'.
    """
    from collateral.models import ReviewItem
    from deals.models import FinancialReview, ResearchItem
    if cim.financial_review.status!=FinancialReview.Status.APPROVED:raise ValidationError('The financial review must be approved')
    if cim.financial_review.deal_id!=cim.deal_id:raise ValidationError('The financial review belongs to another deal')
    pages=cim.pages or []
    if not pages:raise ValidationError('The CIM has no pages')
    if any(not p.get('render_file_id') for p in pages):raise ValidationError('All CIM pages must be rendered before release')
    cited={str(i) for p in pages for i in p.get('research_item_ids',[])}
    if cited:
        verified=ResearchItem.objects.filter(deal_id=cim.deal_id,id__in=cited,verified_at__isnull=False).count()
        if verified!=len(cited):raise ValidationError('Every cited research statement must be verified')
    if ReviewItem.objects.filter(cim=cim,status=ReviewItem.Status.OPEN,severity=ReviewItem.Severity.CRITICAL).exists():
        raise ValidationError('Unresolved critical findings')
    return True

def validate_titles(website,bbs,subtitle):
    errors=[]
    for k,v,maxlen in [('website',website,140),('bbs',bbs,70),('subtitle',subtitle,70)]:
        if len(v)>maxlen:errors.append(f'{k} title exceeds {maxlen} characters')
    return errors

def bbs_tier(asking_price=None,earnings=None,open_price=False):
    if asking_price is not None:
        return 'Diamond' if asking_price>7_000_000 else 'Showcase'
    if open_price and earnings is not None:
        return 'Diamond' if earnings>2_000_000 else 'Showcase'
    return 'Needs administrative confirmation'


def bbs_tier_code(asking_price=None, earnings=None, open_price=False):
    """(code, reason) for ListingInfo.tier: showcase | diamond | needs_confirmation."""
    if not open_price and asking_price is not None:
        if asking_price > 7_000_000:
            return 'diamond', f'Asking price ${asking_price:,.0f} is above $7,000,000'
        return 'showcase', f'Asking price ${asking_price:,.0f} is $7,000,000 or less'
    if open_price and earnings is not None:
        if earnings > 2_000_000:
            return 'diamond', f'Open price; earnings ${earnings:,.0f} are above $2,000,000'
        return 'showcase', f'Open price; earnings ${earnings:,.0f} are $2,000,000 or less'
    return 'needs_confirmation', 'No asking price or (for open price) earnings on file; the administrator must confirm the tier'
