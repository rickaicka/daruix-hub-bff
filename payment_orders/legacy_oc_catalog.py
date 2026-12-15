"""Only the payment module uses this private read-only Bridge endpoint."""
from rest_framework.exceptions import APIException
from integrations.legacy_bridge.client import LegacyBridgeClient, LegacyBridgeHttpError
from .policy import normalize_pc


class LegacyOCCatalogUnavailable(APIException):
    status_code = 503
    default_detail = 'Catálogo de OCs legadas indisponível.'
    default_code = 'legacy_oc_catalog_unavailable'


def list_legacy_purchase_orders(pc):
    pc = normalize_pc(pc)
    try:
        payload = LegacyBridgeClient().list_payment_purchase_orders(pc)
        if not isinstance(payload, dict) or payload.get('read_only') is not True:
            raise ValueError
        rows = payload['items']
        if not isinstance(rows, list):
            raise ValueError
        result = []
        seen = set()
        for row in rows:
            identifier = row['legacy_id']
            code = row['code']
            if (type(identifier) is not int or identifier < 1 or identifier in seen
                    or normalize_pc(row['pc']) != pc or not isinstance(code, str)
                    or not code or len(code) > 80 or not code.isascii() or not code.isdecimal()):
                raise ValueError
            seen.add(identifier)
            result.append({'id': None, 'legacy_id': identifier, 'code': code,
                           'proposal__code': pc, 'supplier_id': None,
                           'supplier_name': str(row.get('supplier_name') or ''),
                           'legacy_number': str(row.get('legacy_number') or ''),
                           'cancelled': row.get('cancelled') is True,
                           'origin': 'LEGACY', 'read_only': True})
        return result
    except (LegacyBridgeHttpError, KeyError, TypeError, ValueError):
        raise LegacyOCCatalogUnavailable() from None
