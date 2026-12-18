"""Validate the additional read-only fiscal Bridge contracts."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .contract import OC_FIELDS, validate_page

SOURCES = ('CURRENT', 'HISTORY', 'BACKUP')


def validate_historical(payload, **args):
    result = validate_page(payload, **args)
    source = payload.get('order_source')
    sources = payload.get('order_sources')
    conflicts = payload.get('conflicting_fields')
    if (not isinstance(sources, list) or not sources
            or any(s not in SOURCES for s in sources)
            or sources != [s for s in SOURCES if s in sources]
            or source != sources[0]
            or not isinstance(conflicts, list)
            or any(not isinstance(f, str) or f not in OC_FIELDS for f in conflicts)
            or len(set(conflicts)) != len(conflicts)):
        raise ValueError('Invalid historical source metadata')
    return dict(result, order_source=source, order_sources=sources,
                conflicting_fields=conflicts)


def validate_rate(entry, *, tax, reference_date):
    if not isinstance(entry, dict) or not {'rate', 'source', 'rule_id', 'effective_at'} <= entry.keys():
        raise ValueError('Incomplete tax rate')
    rate, source, rule, effective = (entry[k] for k in ('rate', 'source', 'rule_id', 'effective_at'))
    allowed = ('WORK', 'UNCONFIGURED') if tax == 'inss' else (
        'WORK', 'UNCONFIGURED', 'MUNICIPAL', 'INVALID_MUNICIPAL_RULE')
    if source not in allowed:
        raise ValueError('Invalid tax source')
    if source in ('WORK', 'MUNICIPAL'):
        if not isinstance(rate, str):
            raise ValueError('Invalid tax rate')
        try:
            value = Decimal(rate)
            if not value.is_finite() or not 0 < value <= 1:
                raise ValueError('Invalid tax rate')
            if value.quantize(Decimal('0.000000000001')) != value:
                raise ValueError('Unsupported tax precision')
        except InvalidOperation as exc:
            raise ValueError('Invalid tax rate') from exc
    elif rate is not None:
        raise ValueError('Unconfigured rate must be null')
    if source in ('MUNICIPAL', 'INVALID_MUNICIPAL_RULE'):
        if tax != 'iss' or type(rule) is not int or not isinstance(effective, str):
            raise ValueError('Invalid municipal reference')
        if source == 'MUNICIPAL' and rule <= 0:
            raise ValueError('Invalid municipal identifier')
        stamp = datetime.fromisoformat(effective)
        if stamp.tzinfo is not None or stamp > datetime.combine(reference_date, datetime.min.time()):
            raise ValueError('Municipal rule not yet effective')
    elif rule is not None or effective is not None:
        raise ValueError('Unexpected municipal reference')
    return dict(rate=rate, source=source, rule_id=rule, effective_at=effective)


def validate_rates(payload, *, pc, reference_date):
    if (not isinstance(payload, dict) or payload.get('read_only') is not True
            or payload.get('pc') != pc or payload.get('reference_date') != reference_date.isoformat()
            or type(payload.get('work_found')) is not bool):
        raise ValueError('Invalid tax response')
    result = {key: payload[key] for key in ('pc', 'reference_date', 'work_found', 'municipality', 'uf', 'location_source', 'read_only')}
    for key in ('municipality', 'uf', 'location_source'):
        if result[key] is not None and not isinstance(result[key], str):
            raise ValueError('Invalid work location')
    for tax in ('iss', 'inss'):
        result[tax] = validate_rate(payload[tax], tax=tax, reference_date=reference_date)
        if not result['work_found'] and result[tax]['source'] != 'UNCONFIGURED':
            raise ValueError('Unexpected rate for unknown work')
        if result[tax]['source'] == 'MUNICIPAL' and not (result['municipality'] and result['uf']):
            raise ValueError('Missing municipal location')
    return result
