"""Validate a bounded legacy search page without inferring OC or payment eligibility."""
from decimal import Decimal
import unicodedata

from .contract import NF_FIELDS, _project


def normalized(value):
    return unicodedata.normalize('NFC', str(value or '').strip()).upper()


def validate_search(payload, *, pc='', oc_code=None, invoice_number='', supplier='',
                    amount=None, kind=None, situation=None, after_id=0, limit=50):
    if (not isinstance(payload, dict) or payload.get('read_only') is not True
            or payload.get('oc_verified') is not False or payload.get('limit') != limit
            or type(payload.get('limit')) is not int):
        raise ValueError('Invalid fiscal search contract')
    rows, scanned = payload.get('items'), payload.get('scanned')
    if (not isinstance(rows, list) or len(rows) > limit or type(scanned) is not int
            or not len(rows) <= scanned <= 2000 or 'next_after_id' not in payload):
        raise ValueError('Invalid fiscal search pagination')
    last = after_id
    items = []
    for row in rows:
        item = _project(row, NF_FIELDS)
        identifier = item['CODIGO']
        if (type(identifier) is not int or not last < identifier <= 2147483647
                or (pc and normalized(item['pc']) != pc)
                or (oc_code is not None and item['codreq'] != oc_code)
                or (invoice_number and normalized(invoice_number) not in normalized(item['numnf']))
                or (supplier and normalized(supplier) not in normalized(item['fornecnf']))
                or (kind is not None and item['nfTipoLancamento'] != kind)
                or (situation is not None and item['nfSituacao'] != situation)
                or (amount is not None and (item['valor'] is None or Decimal(item['valor']) != amount))):
            raise ValueError('Invalid fiscal result or filter')
        last = identifier
        items.append(item)
    cursor = payload['next_after_id']
    if cursor is not None and (type(cursor) is not int or not after_id < cursor <= 2147483647
                               or cursor < last or not scanned):
        raise ValueError('Invalid fiscal search cursor')
    return dict(items=items, scanned=scanned, limit=limit, next_after_id=cursor,
                read_only=True, oc_verified=False)
