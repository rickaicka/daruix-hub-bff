"""Verify attachment metadata and declared values of individual PDFs."""
import hashlib
import json
from decimal import Decimal

from django.db import connection
from .central_ledger_read import ATTACHMENTS

MAX_PROOFS_PER_ORDER = 50
PROOFS = 'public.payment_orders_central_proof'
SETTLEMENTS = 'public.payment_orders_central_settlement'
EVENTS = 'public.payment_orders_central_order_event'
REQUESTS = 'public.payment_orders_central_order_request'


def attachment_fingerprint(codconta, filename, storage_key, sha256, size, request_id, amount, order_revision):
    raw = json.dumps([codconta, filename, storage_key, sha256, size, str(request_id),
                      format(amount, '.2f'), order_revision], ensure_ascii=False,
                     separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def hub_storage_key(upload_id):
    return f'hub-payments/{upload_id.hex}.pdf'


def verified_proofs(metadata):
    """Return staged/linked totals; None means uncertain provenance.

    A staged proof is not a settlement or a ledger payment. Voided
    documents remain auditable but never contribute to any total.
    """
    summary = {'pending': Decimal('0.00'), 'linked': Decimal('0.00'),
               'pending_count': 0, 'linked_count': 0, 'voided_count': 0, 'count': 0,
               'settlement_ids': set()}
    with connection.cursor() as cursor:
        cursor.execute(f'''
            SELECT a.codconta, a.filename, a.storage_key, a.sha256, a.size_bytes,
                   p.upload_id, p.attachment_fingerprint, p.request_id, r.codconta,
                   p.amount, p.order_revision, p.voided_at, p.settlement_id,
                   e.request_id, e.action, e.revision
              FROM {ATTACHMENTS} a
              LEFT JOIN {PROOFS} p ON p.attachment_id=a.id
              LEFT JOIN {REQUESTS} r ON r.request_id=p.request_id
              LEFT JOIN {SETTLEMENTS} s ON s.settlement_id=p.settlement_id
              LEFT JOIN {EVENTS} e ON e.id=s.event_id
             WHERE a.codconta=%s OR r.codconta=%s
        ''', [metadata.codconta, metadata.codconta])
        for values in cursor.fetchall():
            (parent, name, key, sha, size, upload_id, fingerprint, request_id, linked_parent,
             amount, order_revision, voided_at, settlement_id, event_request,
             event_action, event_revision) = values
            if (upload_id is None or parent != metadata.codconta or linked_parent != parent
                    or request_id != metadata.pk or amount is None or amount <= 0
                    or key != hub_storage_key(upload_id)
                    or fingerprint != attachment_fingerprint(parent, name, key, sha, size,
                                                              request_id, amount, order_revision)):
                return None
            summary['count'] += 1
            if voided_at is not None:
                if settlement_id is not None:
                    return None
                summary['voided_count'] += 1
            elif settlement_id is None:
                if order_revision != metadata.revision:
                    return None
                summary['pending'] += amount
                summary['pending_count'] += 1
            else:
                if (event_request != metadata.pk or event_action != 'SETTLED'
                        or event_revision != metadata.revision
                        or order_revision + 1 != event_revision):
                    return None
                summary['linked'] += amount
                summary['linked_count'] += 1
                summary['settlement_ids'].add(settlement_id)
    return summary
