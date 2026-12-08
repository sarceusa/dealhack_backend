"""Relaunch plan (prototype G1.6.2 `relaunchPlan`, `REOPEN`, `DOWNSTREAM`).

`plan()` is pure: it validates the whole request first and either returns every error or the effects the
relaunch will have. `listings.relaunch()` applies those effects in one transaction.

* Asking price only  -> the CIM stays approved; the price is written and the listing is regenerated.
* Financial figures  -> the CIM is withdrawn and the financials need a fresh review and approval.
* Operations / ownership -> the CIM is withdrawn and those Seller Interview answers are reopened until the
  broker confirms they were updated.
* The listing content is always regenerated for a relaunch.
"""
from decimal import Decimal, InvalidOperation

AREAS = {
    'financials': 'Financial figures',
    'operations': 'Operations & team',
    'ownership': 'Ownership & transition',
    'price': 'Asking price',
}
REOPEN = {
    'operations': {'label': 'Operations & team answers', 'step': 2},
    'ownership': {'label': 'Ownership & transition answers', 'step': 2},
}
CIM_AREAS = ('financials', 'operations', 'ownership')


def _price(value):
    if value in (None, ''):
        return None
    try:
        number = Decimal(str(value).replace(',', '').replace('$', '').strip())
    except (InvalidOperation, ValueError):
        return 'invalid'
    if not number.is_finite() or number <= 0:
        return 'invalid'
    return number.quantize(Decimal('0.01'))


def plan(data):
    """Validate a relaunch request. Returns {'ok', 'errors', 'material', 'areas', 'price', 'notes', 'effects'}."""
    data = data if isinstance(data, dict) else {}
    material = bool(data.get('materialChanges'))
    raw_areas = data.get('areas') or []
    errors = []
    if not isinstance(raw_areas, list):
        raw_areas, errors = [], ['areas must be a list']
    unknown = [a for a in raw_areas if a not in AREAS]
    if unknown:
        errors.append('Unknown change area: ' + ', '.join(map(str, unknown)))
    areas = [a for a in AREAS if a in raw_areas]
    price = _price(data.get('newAskingPrice'))

    if material and not areas:
        errors.append('Choose what changed (at least one area) for a relaunch with material changes')
    if areas and not material:
        errors.append('Change areas were chosen but the relaunch is marked as having no material changes')
    if price == 'invalid':
        errors.append('The new asking price must be a number greater than zero')
    elif 'price' in areas and price is None:
        errors.append('Enter the new asking price')
    elif price is not None and 'price' not in areas:
        errors.append('A new asking price was entered: tick "Asking price" as a changed area')

    revoke_cim = any(a in CIM_AREAS for a in areas)
    reopen = [{'area': a, **REOPEN[a]} for a in areas if a in REOPEN]
    effects = {
        'revokeCim': revoke_cim,
        'keepCim': not revoke_cim,
        'financialReReview': 'financials' in areas,
        'priceChange': str(price) if isinstance(price, Decimal) else None,
        'reopen': reopen,
        'regenerateListing': True,
        'nextStep': 3 if revoke_cim else 4,
    }
    return {'ok': not errors, 'errors': errors, 'material': material, 'areas': areas,
            'price': price if isinstance(price, Decimal) else None,
            'notes': str(data.get('notes') or '').strip()[:4000], 'effects': effects}


def affects_cim(launch):
    """Does this relaunch invalidate the CIM? Older launches without areas fall back to the material flag."""
    if launch is None or launch.number == 0:
        return False
    if launch.areas:
        return any(a in CIM_AREAS for a in launch.areas)
    return bool(launch.has_material_changes)


def open_reopen_items(launch):
    return [item for item in (launch.reopen or []) if item.get('status') == 'open'] if launch else []
